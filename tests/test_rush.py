import os
import subprocess

import numpy as np
import pytest

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"

from podstudio import importer, media
from podstudio.brand import DEFAULT_BRAND, font_assets, validate
from podstudio.jobs import JobManager
from podstudio.pipeline import run_pipeline
from podstudio.project import ProjectStore
from podstudio.rush import edl as E, face as F, render as R, subs as S
from podstudio.rush.frames import frame_times
from podstudio.transcribe.backends import FakeTranscriber
from synth import make_rush_video, rush_script

PTS = np.arange(0, 60, 1 / 25)


def W(w, s, e):
    return dict(w=w, start=s, end=e)


def on_grid(t):
    return bool(np.isclose(PTS, t, atol=1e-6).any())


# ---------------------------------------------------------------- coupes (logique pure)
def test_long_pauses_are_shortened_and_cuts_land_on_frames():
    words = [W("bonjour", 1.0, 1.4), W("à", 1.5, 1.7), W("tous", 4.0, 4.4), W("merci", 4.5, 4.9)]
    e = E.build_edl(words, 8.0, PTS, None, {"max_pause_s": 0.7, "keep_pause_s": 0.25})
    segs = e["segments"]
    assert len(segs) == 2 and e["stats"]["cuts"] == 1
    assert all(on_grid(s["a"]) and (on_grid(s["b"]) or s["b"] >= 7.9) for s in segs)
    removed_mid = segs[1]["a"] - segs[0]["b"]
    gap = 4.0 - 1.7
    assert abs(removed_mid - (gap - (0.25 + 2 * 0.05))) < 0.15       # on garde ~0,35 s de la pause de 2,3 s
    assert segs[0]["a"] > 0.7                                        # blanc de tête retiré
    # pauses courtes : rien n'est coupé
    short = E.build_edl([W("a", 1, 1.3), W("b", 1.6, 1.9), W("c", 2.2, 2.5)], 5.0, PTS, None)
    assert len(short["segments"]) == 1


def test_fillers_are_removed_even_in_short_gaps():
    words = [W("bonjour", 1.0, 1.5), W("euh", 1.55, 1.95), W("tout", 2.0, 2.4), W("le", 2.45, 2.6), W("monde", 2.65, 3.0)]
    e = E.build_edl(words, 6.0, PTS, None)
    assert e["stats"]["fillers_removed"] == 1
    assert any(r["kind"] == "filler" and r["text"] == "euh" for r in e["removed"])
    out = E.map_words(words, e["segments"])
    names = [w["w"] for w in out]
    assert names == ["bonjour", "tout", "le", "monde"]               # « euh » a disparu, rien d'autre
    # les mots gardés ne sont ni raccourcis ni mélangés
    starts = [w["start"] for w in out]
    assert starts == sorted(starts)
    orig = {w["w"]: w["end"] - w["start"] for w in words}
    assert all(abs((w["end"] - w["start"]) - orig[w["w"]]) < 0.045 for w in out)
    # désactivé : l'hésitation reste
    e2 = E.build_edl(words, 6.0, PTS, None, {"remove_fillers": False})
    assert e2["stats"]["fillers_removed"] == 0


def test_restore_puts_a_removed_part_back():
    words = [W("a", 1.0, 1.4), W("b", 4.0, 4.4)]
    e = E.build_edl(words, 8.0, PTS, None)
    before = e["stats"]["final_s"]
    r = e["removed"][1]                                     # la grande pause du milieu
    e2 = E.apply_restore(e, [r["a"]], PTS, words)
    assert e2["stats"]["final_s"] > before + 1.0 and len(e2["segments"]) < len(e["segments"])


def test_noisy_face_samples_give_a_calm_simplified_path():
    rng = np.random.default_rng(0)
    t = np.arange(0, 60, 0.5)
    cx = 0.5 + 0.004 * rng.standard_normal(len(t))
    cx[40:] += 0.2                                          # il se décale franchement à t=20 s
    cx[10] = np.nan                                         # visage non détecté
    cx[30] = 0.9                                            # fausse détection isolée
    s = np.column_stack([t, cx, np.full(len(t), 0.4), np.full(len(t), 0.2)])
    p = F.smooth_path(s)
    assert np.abs(np.diff(p["cx"][:35])).max() < 0.02           # pas de tremblement
    assert abs(p["cx"][30] - 0.5) < 0.05                        # faux positif ignoré
    assert p["cx"][-1] > 0.65                                   # mais le vrai déplacement est suivi
    keep = F.rdp(p["t"], [p["cx"], p["cy"]], 0.004)
    assert len(keep) < len(t) / 4


def test_no_face_found_falls_back_to_centre():
    s = np.column_stack([np.arange(0, 10, 0.5), np.full(20, np.nan), np.full(20, np.nan), np.full(20, np.nan)])
    p = F.smooth_path(s)
    assert p["found"] == 0 and np.allclose(p["cx"], 0.5)


# ---------------------------------------------------------------- sous-titres / marque
def test_ass_uses_brand_colors_font_and_safe_zone():
    words = [W("Bonjour", 1.0, 1.4), W("Hostiaa", 1.5, 2.0), W("à", 2.0, 2.2), W("tous", 2.2, 2.6), W("merci", 3.0, 3.4)]
    b = validate(DEFAULT_BRAND)
    ass = S.build_ass(words, b, 1080, 1920)
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
    assert "&H006E4FFF" in ass                               # accent Corail #FF4F6E en BGR
    assert ass.count("Dialogue:") == 5                       # un événement par mot (style « highlight »)
    assert "Archivo" in ass
    assert f",{int(1920 * 0.20)},1" in ass                   # marge basse : zone sûre TikTok/Reels
    b["subtitles"]["style"] = "karaoke"
    assert "\\kf" in S.build_ass(words, validate(b), 1920, 1080)
    with pytest.raises(media.MediaError):
        validate({"colors": {"primary": "rouge"}})


# ---------------------------------------------------------------- de bout en bout (vidéo réelle synthétique)
class Ctx:
    import threading
    cancel = threading.Event()

    def progress(self, p, m=None):
        pass

    def check(self):
        pass


@pytest.fixture(scope="module")
def rush(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("rush")
    audio, mask = rush_script()
    vid = tmp / "rush.mp4"
    make_rush_video(vid, audio, mask, 30.0)
    store = ProjectStore(tmp / "w")
    pid = store.create("Rush")["id"]
    importer.import_paths(store, pid, [str(vid)])
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "analyse", lambda c: run_pipeline(c, store, pid, FakeTranscriber(), do_proxies=False))["id"], 300)
    assert j["status"] == "done", j
    return store, pid, vid, mask, tmp


def test_frame_times_exact(rush):
    store, pid, vid, *_ = rush
    t = frame_times(str(vid))
    assert len(t) == 750 and abs(np.median(np.diff(t)) - 0.04) < 1e-6 and t[0] == 0


def test_plan_cuts_the_real_silences(rush):
    store, pid, vid, mask, _ = rush
    edl = R.plan_rush(Ctx(), store, pid, None, {})
    st = edl["stats"]
    # 5 vraies pauses de 1,4 à 2,2 s + blanc de tête/queue -> beaucoup plus court
    assert st["cuts"] >= 4 and st["final_s"] < st["original_s"] - 6
    assert st["removed_pct"] > 20
    pts = frame_times(str(vid))
    assert all(np.isclose(pts, s["a"], atol=1e-6).any() for s in edl["segments"])


def probe_frames(path, fps, w, rgb=True):
    cmd = [media.ffmpeg_exe(), "-v", "error", "-i", str(path), "-vf", f"fps={fps},scale={w}:-2", "-an",
           "-f", "rawvideo", "-pix_fmt", "rgb24" if rgb else "gray", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    info = media.probe(path)
    h = int(round(info.height * w / info.width / 2)) * 2
    ch = 3 if rgb else 1
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, ch) if ch == 3 else np.frombuffer(raw, np.uint8).reshape(-1, h, w)


@pytest.fixture(scope="module")
def outputs(rush):
    store, pid, vid, mask, tmp = rush
    jm = JobManager(store)
    s = {"quality": "standard", "formats": ["16:9", "9:16"], "subtitles": True}
    j = jm.wait(jm.submit(pid, "rush", lambda c: R.run_rush(c, store, pid, None, s))["id"], 600)
    assert j["status"] == "done", j
    return j["result"], store, pid


def test_outputs_have_right_format_duration_and_loudness(outputs):
    rep, *_ = outputs
    exp = rep["edl"]["final_s"]
    for fmt, size in (("16:9", (1280, 720)), ("9:16", (1080, 1920))):
        info = media.probe(rep["files"][fmt])
        assert (info.width, info.height) == size, (fmt, info.width, info.height)
        assert info.has_audio and abs(info.duration - exp) < 0.15, (fmt, info.duration, exp)
    a = rep["audio"]
    assert abs(a["lufs"] + 16) <= 0.4 and a["true_peak"] <= -1.0 + 1e-6
    assert abs(a["duration_s"] - a["expected_s"]) < 0.02          # audio et vidéo : même durée


def flash_series(path):
    fr = probe_frames(path, 25, 160)
    g = (fr[..., 1] > 200) & (fr[..., 0] < 90) & (fr[..., 2] < 90)       # le carré vert « la voix parle »
    return g.mean(axis=(1, 2)) > 0.004


@pytest.mark.parametrize("fmt", ["16:9", "9:16"])
def test_audio_and_video_stay_in_sync_after_all_cuts(outputs, fmt):
    rep, *_ = outputs
    path = rep["files"][fmt]
    flash = flash_series(path)                                    # le carré vert = « la voix parle »
    env = media.envelope(path)
    act = (env > 0.3 * np.percentile(env, 95)).astype(float)
    v = np.repeat(flash.astype(float), 4)[: len(act)]
    n = min(len(v), len(act))
    v, act = v[:n] - v[:n].mean(), act[:n] - act[:n].mean()
    half = n // 2
    for lo, hi in ((0, half), (half, n)):                        # début ET fin : pas de dérive cumulée
        seg_v, seg_a = v[lo:hi], act[lo:hi]
        lags = np.arange(-40, 41)
        corr = [np.dot(seg_v[max(0, k):len(seg_v) + min(0, k)], seg_a[max(0, -k):len(seg_a) + min(0, -k)]) for k in lags]
        best = lags[int(np.argmax(corr))] / 100.0
        assert abs(best) <= 0.06, (fmt, lo, best)


def test_vertical_crop_follows_the_face(outputs):
    import cv2
    rep, *_ = outputs
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    g = probe_frames(rep["files"]["9:16"], 1, 270, rgb=False)
    xs = []
    for img in g:
        f = det.detectMultiScale(img, 1.1, 5, minSize=(30, 30))
        if len(f):
            x, y, w, h = max(f, key=lambda r: r[2] * r[3])
            xs.append((x + w / 2) / img.shape[1])
    assert len(xs) >= 0.7 * len(g), (len(xs), len(g))
    assert max(abs(x - 0.5) for x in xs) < 0.2, xs                # sans suivi, il sortirait du cadre (±300 px)


def test_brand_subtitles_are_burned_in(outputs):
    rep, *_ = outputs
    fr = probe_frames(rep["files"]["9:16"], 4, 540)
    accent = np.array([0xFF, 0x4F, 0x6E])
    low = fr[:, int(fr.shape[1] * 0.6):, :, :]
    hits = (np.abs(low.astype(int) - accent).sum(axis=3) < 60).sum(axis=(1, 2))
    assert (hits > 150).sum() >= 8                                # du texte de la couleur de la marque, dans le tiers bas


def test_restore_changes_the_final_length(rush):
    store, pid, *_ = rush
    plan = R.plan_rush(Ctx(), store, pid, None, {})
    r = max(plan["removed"], key=lambda x: x["b"] - x["a"])
    plan2 = R.plan_rush(Ctx(), store, pid, None, {"restore": [r["a"]]})
    assert plan2["stats"]["final_s"] > plan["stats"]["final_s"] + 0.8
