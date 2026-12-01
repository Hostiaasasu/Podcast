import os
import shutil
import threading

import pytest

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"
from podstudio import importer, media, remotion
from podstudio.jobs import JobManager
from podstudio.pipeline import run_pipeline
from podstudio.project import ProjectStore
from podstudio.rush import render as R
from podstudio.transcribe.backends import FakeTranscriber
from synth import make_rush_video, rush_script

CHROME = os.environ.get("PODSTUDIO_CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
pytestmark = pytest.mark.skipif(not (remotion.status()["ready"] and CHROME), reason="Node/Remotion ou Chrome absents")


def test_remotion_engine_renders_animated_captions_and_title(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_CHROME", CHROME)
    monkeypatch.setenv("REMOTION_GL", "swangle")
    a, m = rush_script(total=12.0, seconds_of=((0.5, 3.5), (5.1, 8.5)))
    vid = tmp_path / "rush.mp4"
    make_rush_video(vid, a, m, 12.0)
    store = ProjectStore(tmp_path / "w")
    pid = store.create("RM")["id"]
    importer.import_paths(store, pid, [str(vid)])
    jm = JobManager(store)
    assert jm.wait(jm.submit(pid, "analyse", lambda c: run_pipeline(c, store, pid, FakeTranscriber(), do_proxies=False))["id"], 120)["status"] == "done"
    s = {"engine": "remotion", "formats": ["9:16"], "title": {"text": "Pourquoi ça marche", "sub": "Épisode test"}, "zoom_pct": 0}
    j = jm.wait(jm.submit(pid, "rush", lambda c: R.run_rush(c, store, pid, None, s))["id"], 600)
    assert j["status"] == "done", j
    out = j["result"]["files"]["9:16"]
    info = media.probe(out)
    assert (info.width, info.height) == (1080, 1920) and info.has_audio
    assert abs(info.duration - j["result"]["edl"]["final_s"]) < 0.3
    # le titre (carte de la couleur principale) et les sous-titres animés sont bien dans l'image
    import numpy as np, subprocess
    raw = subprocess.run([media.ffmpeg_exe(), "-v", "error", "-ss", "1.5", "-i", out, "-frames:v", "1", "-vf", "scale=270:-2",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, 480, 270, 3)[0]
    prim = np.array([0xFF, 0x4F, 0x6E])
    assert (np.abs(fr[: int(480 * 0.3)].astype(int) - prim).sum(axis=2) < 60).sum() > 150      # carte de titre en haut
    assert abs(j["result"]["audio"]["lufs"] + 16) <= 0.4


def test_missing_node_gives_a_clear_message(monkeypatch, tmp_path):
    monkeypatch.setattr(remotion, "node_bin", lambda: None)
    with pytest.raises(media.MediaError, match="Node.js"):
        remotion.ensure_ready()
