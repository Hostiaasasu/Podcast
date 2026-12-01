import os
import subprocess
import threading
from xml.etree import ElementTree as ET

import numpy as np
import pytest

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"

from podstudio import importer, media
from podstudio.jobs import JobManager
from podstudio.multicam import render as MR
from podstudio.pipeline import run_pipeline
from podstudio.project import ProjectStore
from podstudio.transcribe.backends import FakeTranscriber
from synth import make_cam_video, voice, warp, write_wav24

SR = 48000
TOTAL = 52.0
A_TURNS = [(1.0, 8.0), (13.0, 19.0), (24.0, 44.0)]
B_TURNS = [(8.5, 12.5), (19.5, 23.5), (36.0, 39.0), (44.5, 50.0), (16.0, 16.6)]
COLORS = {"W": (0, 160, 0), "A": (200, 0, 0), "B": (0, 0, 200)}
CAMS = {"W": ("0x00A000", 3.2, 1 + 60e-6), "A": ("0xC80000", 0.7, 1.0), "B": ("0x0000C8", -0.3, 1 - 80e-6)}


class Ctx:
    cancel = threading.Event()

    def progress(self, p, m=None):
        pass

    def check(self):
        pass


@pytest.fixture(scope="module")
def show(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mc")
    va, vb = voice(A_TURNS, TOTAL, seed=10), voice(B_TURNS, TOTAL, seed=50)
    va[int(30.0 * SR): int(30.7 * SR)] *= 2.8                       # un mot appuyé de Kays à 30 s (emphase)
    rng = np.random.default_rng(1)
    noise = lambda: (rng.standard_normal(len(va)) * 0.001).astype(np.float32)
    mic_a, mic_b = va + 0.035 * vb + noise(), 0.35 * vb + 0.1 * va + noise()
    src = tmp / "src"; src.mkdir()
    write_wav24(src / "kays.wav", mic_a); write_wav24(src / "hugo.wav", mic_b)
    speaking = sorted(A_TURNS + B_TURNS)
    names = {"W": "plan-large.mp4", "A": "serre-kays.mp4", "B": "serre-hugo.mp4"}
    mix = {"W": mic_a + mic_b, "A": mic_a + 0.3 * mic_b, "B": mic_b + 0.3 * mic_a}
    for k, (color, off, sc) in CAMS.items():
        dur = TOTAL * sc + off + 5
        cam_audio = warp(mix[k], off, sc, noise=0.002, gain=0.8, seed=hash(k) % 1000)
        make_cam_video(src / names[k], cam_audio, dur, color, speaking, off, sc)
    store = ProjectStore(tmp / "w")
    pid = store.create("Multicam")["id"]
    importer.import_paths(store, pid, [str(src)])
    shot_role = {"plan-large.mp4": {"kind": "wide"}, "serre-kays.mp4": {"kind": "close", "speaker": "kays"},
                 "serre-hugo.mp4": {"kind": "close", "speaker": "hugo"}}

    def roles(d):
        for m in d["media"]:
            if m["role"] == "camera":
                m["shot"] = shot_role[m["name"]]
    store.mutate(pid, roles)
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "analyse", lambda c: run_pipeline(c, store, pid, FakeTranscriber(), do_proxies=False))["id"], 600)
    assert j["status"] == "done", j
    return store, pid, tmp


def test_all_three_cameras_are_synchronised_with_known_offsets(show):
    store, pid, _ = show
    proj = store.load(pid)
    names = {m["id"]: m["name"] for m in proj["media"]}
    truth = {"plan-large.mp4": (3.2, 60e-6), "serre-kays.mp4": (0.7, 0.0), "serre-hugo.mp4": (-0.3, -80e-6)}
    for cid, sy in proj["sync"].items():
        off, dr = truth[names[cid]]
        assert sy["ok"], (names[cid], sy)
        assert abs(sy["offset_s"] - off) < 0.02, (names[cid], sy["offset_s"], off)


@pytest.fixture(scope="module")
def planned(show):
    store, pid, _ = show
    return MR.plan_multicam(Ctx(), store, pid, {})


def cam_names(store, pid):
    return {m["name"]: m["id"] for m in store.load(pid)["media"] if m["role"] == "camera"}


def test_plan_follows_who_speaks_on_a_real_project(show, planned):
    store, pid, _ = show
    ids = cam_names(store, pid)
    at = lambda t: next(s["cam"] for s in planned["shots"] if s["a"] <= t < s["b"])
    assert at(4.0) == ids["serre-kays.mp4"] and at(10.5) == ids["serre-hugo.mp4"] and at(21.5) == ids["serre-hugo.mp4"]
    assert at(37.5) == ids["plan-large.mp4"]                       # voix superposées
    assert at(16.3) == ids["serre-kays.mp4"]                       # le « mm » de Hugo ne fait pas changer de plan
    assert min(s["b"] - s["a"] for s in planned["shots"]) >= 1.95
    assert any(abs(z["t"] - 30.3) < 1.0 for z in planned["zooms"]), planned["zooms"]      # zoom sur le mot appuyé
    ts = [z["t"] for z in planned["zooms"]]
    assert all(b - a >= 9.0 for a, b in zip(ts, ts[1:]))


def frames_rgb(path, fps, w=320):
    info = media.probe(path)
    h = int(round(info.height * w / info.width / 2)) * 2
    raw = subprocess.run([media.ffmpeg_exe(), "-v", "error", "-i", str(path), "-vf", f"fps={fps},scale={w}:{h}", "-an",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)


@pytest.fixture(scope="module")
def rendered(show, planned):
    store, pid, _ = show
    jm = JobManager(store)
    s = {"resolution": "720p", "quality": "standard"}
    j = jm.wait(jm.submit(pid, "multicam", lambda c: MR.run_multicam(c, store, pid, s))["id"], 900)
    assert j["status"] == "done", j
    return j["result"]


def test_output_shows_the_planned_camera_at_every_moment(show, planned, rendered):
    store, pid, _ = show
    ids = {v: k for k, v in cam_names(store, pid).items()}
    t0 = planned["trim"][0]
    info = media.probe(rendered["files"]["mp4"])
    assert (info.width, info.height) == (1280, 720) and info.has_audio
    assert abs(info.duration - rendered["expected_s"]) < 0.15
    fr = frames_rgb(rendered["files"]["mp4"], 5)
    short = {"plan-large.mp4": "W", "serre-kays.mp4": "A", "serre-hugo.mp4": "B"}
    ok = bad = 0
    for k, img in enumerate(fr):
        t = t0 + k / 5 + 0.1
        sh = next((s for s in planned["shots"] if s["a"] <= t < s["b"]), None)
        near_cut = any(abs(t - c) < 0.25 for s in planned["shots"] for c in (s["a"], s["b"]))
        if sh is None or near_cut:
            continue
        c = img[img.shape[0] // 3: 2 * img.shape[0] // 3, img.shape[1] // 2:].reshape(-1, 3).mean(0)
        got = min(COLORS, key=lambda n: np.abs(c - COLORS[n]).sum())
        want = short[ids[sh["cam"]]]
        ok, bad = ok + (got == want), bad + (got != want)
    assert ok > 50 and bad <= 0.03 * (ok + bad), (ok, bad)


def test_image_stays_in_sync_with_the_final_audio_despite_camera_offsets_and_drift(rendered):
    path = rendered["files"]["mp4"]
    fr = frames_rgb(path, 25, w=320)
    box = fr[:, 6:56, 6:56, :]                                      # le carré « quelqu'un parle » (≈ 10..50 px à cette échelle)
    flash = (box.min(axis=3) > 200).mean(axis=(1, 2)) > 0.3
    env = media.envelope(path)
    act = (env > 0.3 * np.percentile(env, 95)).astype(float)
    v = np.repeat(flash.astype(float), 4)[: len(act)]
    n = min(len(v), len(act)); v, act = v[:n] - v[:n].mean(), act[:n] - act[:n].mean()
    half = n // 2
    for lo, hi in ((0, half), (half, n)):
        sv, sa = v[lo:hi], act[lo:hi]
        lags = np.arange(-40, 41)
        corr = [np.dot(sv[max(0, k):len(sv) + min(0, k)], sa[max(0, -k):len(sa) + min(0, -k)]) for k in lags]
        assert abs(lags[int(np.argmax(corr))] / 100.0) <= 0.07, (lo, lags[int(np.argmax(corr))])


def test_audio_level_and_exports(rendered):
    assert abs(rendered["audio"]["lufs"] + 16) <= 0.4 and rendered["audio"]["true_peak"] <= -1.0 + 1e-6
    edl = open(rendered["files"]["edl"], encoding="utf-8").read()
    assert edl.count(" V     C ") == rendered["stats"]["shots"] and "AUDIO" in edl
    root = ET.fromstring(open(rendered["files"]["fcpxml"], encoding="utf-8").read().split("\n", 2)[2])
    assert len(list(root.find(".//spine"))) == rendered["stats"]["shots"]


def test_subtitles_are_burned_in(rendered):
    fr = frames_rgb(rendered["files"]["mp4"], 3, w=480)
    accent = np.array([0xFF, 0x4F, 0x6E])
    low = fr[:, int(fr.shape[1] * 0.55):]
    q = low.astype(int)
    hits = ((q[..., 0] > 200) & (q[..., 1] > 55) & (q[..., 1] < 150) & (q[..., 2] > 70) & (q[..., 2] < 170)).sum(axis=(1, 2))      # rose corail, même réduit à 480 px
    assert (hits > 15).sum() >= 8


def test_manual_correction_is_saved_and_rendered_in_the_timeline(show, planned):
    store, pid, _ = show
    ids = cam_names(store, pid)
    shots = [dict(s) for s in planned["shots"]]
    shots[0]["cam"] = ids["plan-large.mp4"]; shots[0]["kind"] = "wide"; shots[0]["why"] = "manuel"
    saved = MR.save_shots(store, pid, shots, None)
    assert saved["shots"][0]["cam"] == ids["plan-large.mp4"] and saved["manual"]
    bad = [dict(shots[0]), dict(shots[1], a=shots[1]["a"] + 1.0)]
    with pytest.raises(media.MediaError, match="trou"):
        MR.save_shots(store, pid, bad, None)
    MR.plan_multicam(Ctx(), store, pid, {})                       # régénérer remet le montage automatique


def test_single_camera_montage_renders(show):
    """Une seule caméra utilisée : un seul plan, pas d'aiguillage (streamselect exige 2 entrées)."""
    store, pid, _ = show
    saved = {m["id"]: m.get("shot") for m in store.load(pid)["media"] if m["role"] == "camera"}
    def only_wide(d):
        for m in d["media"]:
            if m["role"] == "camera":
                m["shot"] = {"kind": "wide"} if m["name"] == "plan-large.mp4" else {"kind": "ignore"}
    store.mutate(pid, only_wide)
    try:
        plan = MR.plan_multicam(Ctx(), store, pid, {})
        assert len(plan["shots"]) == 1 and plan["shots"][0]["kind"] == "wide"
        jm = JobManager(store)
        j = jm.wait(jm.submit(pid, "multicam", lambda c: MR.run_multicam(c, store, pid, {"resolution": "720p", "quality": "standard"}, "solo"))["id"], 600)
        assert j["status"] == "done", j
        assert abs(media.probe(j["result"]["files"]["mp4"]).duration - j["result"]["expected_s"]) < 0.15
    finally:
        store.mutate(pid, lambda d: [m.__setitem__("shot", saved[m["id"]]) for m in d["media"] if m["role"] == "camera"])
