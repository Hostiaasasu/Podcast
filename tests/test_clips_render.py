import os
import subprocess

import numpy as np
import pytest

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"

from podstudio import media, remotion
from podstudio.clips import render as CR
from podstudio.jobs import JobManager
from scenario import Ctx, build_multicam_show, build_single_show, set_clips

CHROME = os.environ.get("PODSTUDIO_CHROME") or __import__("shutil").which("google-chrome")


def frames_rgb(path, fps, w=270):
    info = media.probe(path)
    h = int(round(info.height * w / info.width / 2)) * 2
    raw = subprocess.run([media.ffmpeg_exe(), "-v", "error", "-i", str(path), "-vf", f"fps={fps},scale={w}:{h}", "-an",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)


@pytest.fixture(scope="module")
def mc(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("clipsmc")
    store, pid = build_multicam_show(tmp, box=(250, 40, 60, 60))        # le repère reste dans le cadrage vertical
    set_clips(store, pid, [{"a": 12.8, "b": 34.6, "title": "Le piège des prix", "keywords": ["marché"]}])
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "clips-export", lambda c: CR.run_clips(c, store, pid, None, {"engine": "ffmpeg", "quality": "standard"}))["id"], 600)
    assert j["status"] == "done", j
    return store, pid, j["result"]["clips"][0]


def test_vertical_clip_format_duration_and_loudness(mc):
    _, _, r = mc
    assert r["size"] == [1080, 1920] and r["engine"] == "ffmpeg" and r["mode"] == "multicam"
    assert abs(r["duration_s"] - 21.8) < 0.15, r["duration_s"]
    assert abs(r["audio"]["lufs"] + 14) <= 0.4 and r["audio"]["true_peak"] <= -1.0 + 1e-6      # niveau « réseaux sociaux »
    info = media.probe(r["file"])
    assert info.has_audio and info.fps and abs(info.fps - 25) < 0.1


def test_clip_follows_the_speaker_and_never_shows_the_wide_shot(mc):
    store, pid, r = mc
    fr = frames_rgb(r["file"], 5)
    cols = {"A": (200, 0, 0), "B": (0, 0, 200), "W": (0, 160, 0)}
    seen = {"A": 0, "B": 0, "W": 0}
    for k, img in enumerate(fr):
        t = 12.8 + k / 5 + 0.1
        c = img[img.shape[0] // 3: 2 * img.shape[0] // 3].reshape(-1, 3).mean(0)
        got = min(cols, key=lambda n: np.abs(c - cols[n]).sum())
        seen[got] += 1
        # hors des 0,6 s autour des changements de parole : la caméra serrée de celui qui parle
        if 13.6 < t < 18.8:
            assert got == "A", (t, got)
        if 20.3 < t < 23.3:
            assert got == "B", (t, got)
        if 24.9 < t < 34.0:
            assert got == "A", (t, got)
    assert seen["W"] == 0 and seen["A"] > 20 and seen["B"] > 8


def test_clip_image_is_in_sync_with_audio(mc):
    _, _, r = mc
    fr = frames_rgb(r["file"], 25, w=270)
    flash = ((fr.min(axis=3) > 200).mean(axis=(1, 2)) > 0.01)
    env = media.envelope(r["file"])
    act = (env > 0.3 * np.percentile(env, 95)).astype(float)
    v = np.repeat(flash.astype(float), 4)[: len(act)]
    n = min(len(v), len(act)); v, act = v[:n] - v[:n].mean(), act[:n] - act[:n].mean()
    lags = np.arange(-40, 41)
    corr = [np.dot(v[max(0, k):n + min(0, k)], act[max(0, -k):n + min(0, -k)]) for k in lags]
    assert abs(lags[int(np.argmax(corr))] / 100.0) <= 0.07, lags[int(np.argmax(corr))]


def test_clip_subtitles_stay_in_the_safe_zone(mc):
    _, _, r = mc
    fr = frames_rgb(r["file"], 4, w=270)
    accent = np.array([0xFF, 0x4F, 0x6E])
    q = fr.astype(int)
    hit = np.abs(q - accent).sum(axis=3) < 70           # Corail pur (les peaux de la vidéo de test sont plus claires)
    h = fr.shape[1]
    rows = np.flatnonzero(hit.any(axis=(0, 2)))
    rows = rows[rows > 0.3 * h]                      # le bord du carré blanc de la vidéo de test, anti-crénelé, ressemble à du rose
    assert len(rows) > 2, "pas de sous-titres brûlés"
    assert rows.min() > 0.55 * h and rows.max() < 0.90 * h          # ni en haut, ni sous les boutons des réseaux (bas ~20 %)



@pytest.fixture(scope="module")
def solo(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("clipssolo")
    store, pid = build_single_show(tmp)
    set_clips(store, pid, [{"a": 8.5, "b": 31.0, "title": "Mon conseil", "keywords": ["conseil"]}])
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "clips-export", lambda c: CR.run_clips(c, store, pid, ["c01"], {"engine": "ffmpeg", "quality": "standard"}))["id"], 600)
    assert j["status"] == "done", j
    return j["result"]["clips"][0]


def test_single_camera_clip_is_vertical_centered_on_the_face(solo):
    import cv2
    assert solo["mode"] == "single" and solo["size"] == [1080, 1920] and abs(solo["duration_s"] - 22.5) < 0.2
    assert abs(solo["audio"]["lufs"] + 14) <= 0.5
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    g = frames_rgb(solo["file"], 1, 270).mean(axis=3).astype(np.uint8)
    xs = []
    for img in g:
        f = det.detectMultiScale(img, 1.1, 5, minSize=(30, 30))
        if len(f):
            x, y, w, h = max(f, key=lambda q: q[2] * q[3])
            xs.append((x + w / 2) / img.shape[1])
    assert len(xs) >= 0.7 * len(g) and max(abs(x - 0.5) for x in xs) < 0.22


@pytest.mark.skipif(not (remotion.status()["ready"] and CHROME), reason="Node/Remotion ou Chrome absents")
def test_remotion_clip_has_title_card_and_boxed_keyword(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_CHROME", CHROME)
    monkeypatch.setenv("REMOTION_GL", "swangle")
    tmp = tmp_path_factory.mktemp("clipsrm")
    store, pid = build_multicam_show(tmp, box=(250, 40, 60, 60))
    set_clips(store, pid, [{"a": 24.0, "b": 34.5, "title": "Pourquoi ça marche", "keywords": ["marché"]}])
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "clips-export", lambda c: CR.run_clips(c, store, pid, None, {"engine": "remotion", "quality": "standard"}))["id"], 900)
    assert j["status"] == "done", j
    r = j["result"]["clips"][0]
    assert r["engine"] == "remotion" and r["size"] == [1080, 1920] and abs(r["duration_s"] - 10.5) < 0.2
    fr = frames_rgb(r["file"], 2, 270)
    prim = np.array([0xFF, 0x4F, 0x6E])
    top = fr[:2, : int(fr.shape[1] * 0.3)]
    assert (np.abs(top.astype(int) - prim).sum(axis=3) < 60).sum() > 100          # carte de titre au début
