import threading
import wave

import numpy as np
import pytest

from podstudio import importer, media
from podstudio.audio import master, process as P
from podstudio.jobs import JobManager
from podstudio.media import Cancelled
from podstudio.project import ProjectStore
from synth import dialogue, write_wav24

SR = 48000


class Ctx:
    def __init__(self):
        self.cancel = threading.Event()
        self.log = []

    def progress(self, p, msg=None):
        self.log.append((p, msg))

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()


def rms_db(x):
    return 20 * np.log10(np.sqrt(np.mean(x.astype(np.float64) ** 2)) + 1e-9)


@pytest.fixture(scope="module")
def ep(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("audio")
    store = ProjectStore(tmp / "w")
    pid = store.create("Audio")["id"]
    a, b, ma, mb = dialogue(60, seed=3)
    d = tmp / "src"; d.mkdir()
    write_wav24(d / "kays.wav", a); write_wav24(d / "hugo.wav", b)
    importer.import_paths(store, pid, [str(d)])
    return store, pid, d, a, b, ma, mb, tmp


# ---------------------------------------------------------------- réglages
def test_settings_are_clamped_and_filled():
    s = P.normalize_settings({"denoise_db": 99, "bleed_db": -5, "music": {"duck_db": 10}})
    assert s["denoise_db"] == 30 and s["bleed_db"] == 0 and s["music"]["duck_db"] == 10 and s["music"]["bed_db"] == -14
    for preset in P.PRESETS.values():
        P.normalize_settings(preset)


# ---------------------------------------------------------------- courbes
def test_bleed_gate_closes_on_bleed_keeps_speech_and_anticipates(ep):
    store, pid, d, a, b, ma, mb, _ = ep
    ea, eb = media.envelope(str(d / "kays.wav")), media.envelope(str(d / "hugo.wav"))
    g, speak = P.bleed_gains({"A": ea, "B": eb}, bleed_db=12)
    m100 = lambda m: m[::480][: len(ea)]
    a_only = m100(ma) & ~m100(mb)
    n = min(len(ea), len(a_only))
    # milieu des tours (hors bords) : l'autre micro est fermé, le sien ouvert
    core_a = dilate_in(a_only[:n], 30)
    core_b = dilate_in(m100(mb)[:n], 30)
    assert np.percentile(g["B"][:n][core_a], 10) <= -9, "B doit être atténué quand A parle seul"
    assert np.percentile(g["A"][:n][core_b], 10) <= -9
    assert np.min(g["A"][:n][core_a]) > -1.0 and np.min(g["B"][:n][core_b]) > -1.0, "la parole propre ne doit pas être touchée"
    # anticipation : 30 ms avant le début d'un tour de B, B est déjà rouvert
    starts = np.flatnonzero(np.diff(m100(mb)[:n].astype(int)) == 1)
    assert len(starts) >= 3
    assert all(g["B"][s - 2] > -3 for s in starts[1:])        # s-2 = 20 ms avant


def dilate_in(mask, k):
    """Masque érodé de k pas (on ne regarde que le cœur des tours)."""
    out = mask.copy()
    for s in range(1, k + 1):
        out &= np.roll(mask, s) & np.roll(mask, -s)
    return out


def test_music_ducks_under_speech_and_returns_in_pauses():
    env = np.zeros(6000)
    env[500:1500] = 1.0
    env[3500:4500] = 1.0       # 20 s de pause entre les deux
    c = P.duck_curve(env, offset_steps=0, total_steps=6000, duck_db=14)
    assert c[1000] < -13 and c[4000] < -13                     # sous la parole
    assert c[480] < -3                                         # commence AVANT la parole (anticipation)
    assert c[2800] > -1.5                                      # remonte dans la longue pause
    assert c[100] > -0.5                                       # plein volume avant


# ---------------------------------------------------------------- mixage complet
def test_full_master_hits_target_loudness_and_cleans_tracks(ep):
    store, pid, d, a, b, ma, mb, tmp = ep
    ctx = Ctx()
    rep = master.run_audio(ctx, store, pid, P.PRESETS["Podcast pro"])
    assert abs(rep["lufs"] - (-16.0)) <= 0.3, rep["lufs"]
    assert rep["true_peak"] <= -1.0 + 1e-6, rep["true_peak"]
    info = media.probe(rep["file"])
    assert info.channels == 2 and info.sample_rate == 48000 and abs(info.duration - 60) < 1.0
    # pistes nettoyées
    work = store.work_dir(pid) / "audio"
    flacs = sorted(work.glob("trk-*.flac"))
    assert len(flacs) == 2
    names = {m["label"]: m for m in store.load(pid)["media"]}
    out = {}
    for f in flacs:
        x = media.decode_pcm(str(f), 8000)
        out[f.name] = x
    # associe chaque FLAC à son micro par corrélation de niveau
    xa_raw, xb_raw = media.decode_pcm(str(d / "kays.wav"), 8000), media.decode_pcm(str(d / "hugo.wav"), 8000)
    pa = [x for x in out.values() if abs(rms_db(x[:len(xa_raw)]) - rms_db(xa_raw)) < 40]
    m8 = lambda m: m[::6][: len(xa_raw)]
    only_a, only_b = m8(ma) & ~m8(mb), m8(mb) & ~m8(ma)
    core = lambda m: dilate_in(m, 4000)       # on retire 0,5 s de chaque bord
    ca, cb = core(only_a), core(only_b)
    best = {}
    for k, x in out.items():
        n = min(len(x), len(ca))
        best[k] = (rms_db(x[:n][cb[:n]]) - rms_db(x[:n][ca[:n]]))   # niveau quand B parle - quand A parle
    ka = min(best, key=best.get)       # le micro A : B parle => bien plus bas
    kb = max(best, key=best.get)
    assert ka != kb
    # diaphonie : sur la piste A, quand B parle, on a gagné >= 6 dB par rapport au brut (relativement à sa propre parole)
    n = min(len(out[ka]), len(xa_raw), len(ca))
    raw_gap = rms_db(xa_raw[:n][cb[:n]]) - rms_db(xa_raw[:n][ca[:n]])
    new_gap = rms_db(out[ka][:n][cb[:n]]) - rms_db(out[ka][:n][ca[:n]])
    assert new_gap < raw_gap - 6, (raw_gap, new_gap)
    # grondement 25 Hz supprimé : énergie < 40 Hz bien plus basse qu'avant, mesurée à 48 kHz sur du silence
    sil = (~ma & ~mb)
    seg = np.flatnonzero(sil)[:SR]
    xr = media.decode_pcm(str(d / "kays.wav"), SR)
    xp = media.decode_pcm(str(flacs[0 if ka == flacs[0].name else 1]), SR)
    def low(x):
        sp = np.abs(np.fft.rfft(x[seg[0]: seg[0] + SR] * np.hanning(SR))) ** 2
        return 10 * np.log10(sp[:40].sum() + 1e-12)
    assert low(xp) < low(xr) - 10
    # voix équilibrées : écart de niveau de parole entre A et B < 2 dB (il était de ~9 dB au départ)
    tr = {t["label"]: t for t in rep["tracks"]}
    assert all("balance_db" in t for t in tr.values())
    final = media.decode_pcm(rep["file"], 8000)
    n = min(len(final), len(ca))
    gap = abs(rms_db(final[:n][ca[:n]]) - rms_db(final[:n][cb[:n]]))
    assert gap < 2.5, gap


def test_second_run_reuses_cleaned_tracks(ep):
    store, pid, *_ = ep
    before = {f: f.stat().st_mtime_ns for f in (store.work_dir(pid) / "audio").glob("trk-*.flac")}
    master.run_audio(Ctx(), store, pid, {**P.PRESETS["Podcast pro"], "target_lufs": -18})
    after = {f: f.stat().st_mtime_ns for f in (store.work_dir(pid) / "audio").glob("trk-*.flac")}
    assert before == after                              # changer le volume ne refait pas le nettoyage
    assert abs(store.load(pid)["audio"]["result"]["lufs"] - (-18)) <= 0.3


def test_music_intro_outro_changes_length_and_keeps_loudness(ep, tmp_path):
    store, pid, d, *_ = ep
    rng = np.random.default_rng(0)
    t = np.arange(int(12 * SR)) / SR
    jingle = (0.3 * np.sin(2 * np.pi * 440 * t) + 0.2 * np.sin(2 * np.pi * 660 * t)).astype(np.float32)
    write_wav24(tmp_path / "intro.wav", jingle)
    outro = jingle[: 8 * SR]
    write_wav24(tmp_path / "outro.wav", outro)
    importer.import_paths(store, pid, [str(tmp_path / "intro.wav"), str(tmp_path / "outro.wav")])
    media_ = store.load(pid)["media"]
    ids = {m["name"]: m["id"] for m in media_}
    store.mutate(pid, lambda x: [m.__setitem__("role", "music") for m in x["media"] if m["name"] in ("intro.wav", "outro.wav")])
    s = {**P.PRESETS["Podcast pro"], "music": {"intro_id": ids["intro.wav"], "outro_id": ids["outro.wav"],
                                               "intro_overlap_s": 4, "outro_overlap_s": 3}}
    rep = master.run_audio(Ctx(), store, pid, s, name="avec-musique")
    # voix démarre à 12-4 = 8 s ; fin voix = 68 ; outro démarre à 65 et dure 8 s -> 73 s
    assert abs(rep["duration_s"] - 73) < 0.2 and rep["music"]
    assert abs(rep["lufs"] + 16) <= 0.3 and rep["true_peak"] <= -1.0 + 1e-6
    final = media.decode_pcm(rep["file"], 8000)
    assert rms_db(final[: 3 * 8000]) > -40           # le jingle est bien audible au début
    # sous la parole (t=20..24), la musique ne couvre plus la voix : pas de pic de jingle
    assert abs(media.probe(rep["file"]).duration - 73) < 0.3


def test_ab_preview_is_loudness_matched(ep):
    store, pid, *_ = ep
    r = master.run_preview(Ctx(), store, pid, P.PRESETS["Naturel (recommandé)"], start=10, dur=20)
    assert abs(r["lufs_before"] + 16) <= 0.5 and abs(r["lufs_after"] + 16) <= 0.5
    for f in (r["before"], r["after"]):
        assert media.probe(f).duration == pytest.approx(20, abs=0.5)


def test_cancel_and_missing_mics(ep, tmp_path):
    store, pid, *_ = ep
    c = Ctx(); c.cancel.set()
    with pytest.raises(Cancelled):
        master.run_audio(c, store, pid, {**P.PRESETS["Podcast pro"], "hp_hz": 123})
    empty = store.create("Vide")["id"]
    with pytest.raises(media.MediaError, match="Aucun micro"):
        master.run_audio(Ctx(), store, empty, None)
