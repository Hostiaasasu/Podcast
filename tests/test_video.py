import json
import subprocess

import pytest

from podstudio import importer, media
from podstudio.jobs import JobManager
from podstudio.pipeline import run_pipeline
from podstudio.project import ProjectStore
from podstudio.transcribe.backends import FakeTranscriber
from synth import speech_like, warp, write_wav16, write_wav24


def make_video(path, audio, seconds, size="1920x1080", rotate=None):
    cmd = [media.ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25",
           "-i", str(audio), "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k"]
    if rotate:
        cmd += ["-metadata:s:v:0", f"rotate={rotate}"]
    subprocess.run(cmd + [str(path)], check=True)


def test_probe_video_and_wav(tmp_path):
    write_wav16(tmp_path / "a.wav", speech_like(5))
    make_video(tmp_path / "v.mp4", tmp_path / "a.wav", 5)
    v, a = media.probe(tmp_path / "v.mp4"), media.probe(tmp_path / "a.wav")
    assert v.has_video and (v.width, v.height) == (1920, 1080) and abs(v.fps - 25) < .1 and v.has_audio
    assert abs(v.duration - 5) < .2
    assert not a.has_video and a.has_audio and a.sample_rate == 48000 and a.channels == 1


def test_unreadable_file_gives_french_error(tmp_path):
    (tmp_path / "x.mp4").write_bytes("pas une vidéo".encode())
    with pytest.raises(media.MediaError, match="lisible"):
        media.probe(tmp_path / "x.mp4")


def test_pipeline_with_camera_syncs_and_makes_proxy(tmp_path):
    store = ProjectStore(tmp_path / "w")
    pid = store.create("Cam")["id"]
    d = tmp_path / "src"; d.mkdir()
    a, b = speech_like(150, seed=1), speech_like(150, seed=2)
    ma, mb = a + 0.1 * b, b + 0.1 * a
    write_wav24(d / "kays.wav", ma); write_wav24(d / "hugo.wav", mb)
    cam = warp(ma + mb, 5.5, 1 + 90e-6, noise=0.01)
    write_wav16(d / "cam.wav", cam)
    make_video(d / "cam1.mp4", d / "cam.wav", len(cam) / 48000)
    (d / "cam.wav").unlink()
    r = importer.import_paths(store, pid, [str(d)])        # un dossier entier : vidéo + WAV
    roles = sorted(m["role"] for m in r["added"])
    assert roles == ["camera", "mic", "mic"] and not r["errors"]
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "analyse", lambda ctx: run_pipeline(ctx, store, pid, FakeTranscriber()))["id"], 300)
    assert j["status"] == "done", j
    proj = store.load(pid)
    cam_id = next(m["id"] for m in proj["media"] if m["role"] == "camera")
    s = proj["sync"][cam_id]
    assert s["ok"], s
    assert abs(s["offset_s"] - 5.5) < 0.03 and abs(s["drift_ppm"] - 90) < 40, s   # aac + courte durée
    proxy = next((store.work_dir(pid) / "proxies").glob("*.mp4"))
    info = media.probe(proxy)
    assert info.height == 540 and info.has_audio
    # 2e lancement : tout est en cache, rien n'est refait
    j2 = jm.wait(jm.submit(pid, "analyse", lambda ctx: run_pipeline(ctx, store, pid, FakeTranscriber()))["id"], 300)
    assert j2["status"] == "done"


def test_rush_mode_uses_camera_audio_when_no_mic(tmp_path):
    store = ProjectStore(tmp_path / "w")
    pid = store.create("Rush")["id"]
    write_wav16(tmp_path / "a.wav", speech_like(60, seed=5))
    make_video(tmp_path / "rush.mp4", tmp_path / "a.wav", 60, size="1280x720")
    importer.import_paths(store, pid, [str(tmp_path / "rush.mp4")])
    jm = JobManager(store)
    j = jm.wait(jm.submit(pid, "analyse", lambda ctx: run_pipeline(ctx, store, pid, FakeTranscriber()))["id"], 120)
    assert j["status"] == "done", j
    t = json.loads((store.path(pid) / "transcript" / "transcript.json").read_text())
    assert t["timebase"].startswith("camera:") and len(t["words"]) > 20
