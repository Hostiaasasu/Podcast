"""Scénarios partagés : épisode à 2 micros + 3 caméras (décalées, avec dérive), ou vidéo seule."""
import threading

import numpy as np

from podstudio import importer
from podstudio.jobs import JobManager
from podstudio.pipeline import run_pipeline
from podstudio.project import ProjectStore
from podstudio.transcribe.backends import FakeTranscriber
from synth import make_cam_video, make_rush_video, rush_script, voice, warp, write_wav24

SR = 48000
TOTAL = 52.0
A_TURNS = [(1.0, 8.0), (13.0, 19.0), (24.0, 44.0)]
B_TURNS = [(8.5, 12.5), (19.5, 23.5), (36.0, 39.0), (44.5, 50.0), (16.0, 16.6)]
CAMS = {"plan-large.mp4": ("0x00A000", 3.2, 1 + 60e-6), "serre-kays.mp4": ("0xC80000", 0.7, 1.0), "serre-hugo.mp4": ("0x0000C8", -0.3, 1 - 80e-6)}
ROLES = {"plan-large.mp4": {"kind": "wide"}, "serre-kays.mp4": {"kind": "close", "speaker": "kays"},
         "serre-hugo.mp4": {"kind": "close", "speaker": "hugo"}}


class Ctx:
    cancel = threading.Event()

    def progress(self, p, m=None):
        pass

    def check(self):
        pass


def build_multicam_show(tmp, box=(20, 20, 80, 80), roles=ROLES):
    tmp.mkdir(parents=True, exist_ok=True)
    va, vb = voice(A_TURNS, TOTAL, seed=10), voice(B_TURNS, TOTAL, seed=50)
    va[int(30.0 * SR): int(30.7 * SR)] *= 2.8
    rng = np.random.default_rng(1)
    noise = lambda: (rng.standard_normal(len(va)) * 0.001).astype(np.float32)
    mic_a, mic_b = va + 0.035 * vb + noise(), 0.35 * vb + 0.1 * va + noise()
    src = tmp / "src"
    src.mkdir()
    write_wav24(src / "kays.wav", mic_a)
    write_wav24(src / "hugo.wav", mic_b)
    speaking = sorted(A_TURNS + B_TURNS)
    mix = {"plan-large.mp4": mic_a + mic_b, "serre-kays.mp4": mic_a + 0.3 * mic_b, "serre-hugo.mp4": mic_b + 0.3 * mic_a}
    for name, (color, off, sc) in CAMS.items():
        dur = TOTAL * sc + off + 5
        make_cam_video(src / name, warp(mix[name], off, sc, noise=0.002, gain=0.8, seed=abs(hash(name)) % 1000), dur, color,
                       speaking, off, sc, box=box)
    store = ProjectStore(tmp / "w")
    pid = store.create("Clips")["id"]
    importer.import_paths(store, pid, [str(src)])

    def setroles(d):
        for m in d["media"]:
            if m["role"] == "camera" and m["name"] in roles:
                m["shot"] = roles[m["name"]]
    store.mutate(pid, setroles)
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "analyse", lambda c: run_pipeline(c, store, pid, FakeTranscriber(), do_proxies=False))["id"], 600)
    assert j["status"] == "done", j
    return store, pid


def build_single_show(tmp, seconds=34.0):
    tmp.mkdir(parents=True, exist_ok=True)
    audio, mask = rush_script(seconds_of=((0.5, 7.5), (8.5, 15.5), (17.0, 25.0), (26.0, 33.0)), total=seconds)
    vid = tmp / "entretien.mp4"
    make_rush_video(vid, audio, mask, seconds)
    store = ProjectStore(tmp / "w")
    pid = store.create("Solo")["id"]
    importer.import_paths(store, pid, [str(vid)])
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "analyse", lambda c: run_pipeline(c, store, pid, FakeTranscriber(), do_proxies=False))["id"], 300)
    assert j["status"] == "done", j
    return store, pid


def set_clips(store, pid, items):
    full = []
    for i, c in enumerate(items, 1):
        full.append(dict({"id": f"c{i:02d}", "sa": 0, "sb": 0, "dur": round(c["b"] - c["a"], 1), "title": "Un clip", "hook": "", "category": "conseil",
                          "score": 80, "reason": "", "keywords": [], "status": "approved", "engine": "claude"}, **c))
    store.mutate(pid, lambda d: d.__setitem__("clips", {"items": full, "settings": {"min_s": 20, "max_s": 60}, "usage": {}}))
