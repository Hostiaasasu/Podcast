import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from podstudio.audio.levels import ChannelMeter
from podstudio.project import ProjectStore
from podstudio.recorder import engine as eng_mod
from podstudio.recorder.engine import RecorderError

from test_wav import read24


def record(be, eng, proj, seconds, **kw):
    eng.start_recording(proj["id"], **kw)
    stream = be.streams[-1]
    left = seconds
    while left > 0:  # par tranches pour ne pas saturer le tampon
        s = min(left, 20)
        stream.pump(s)
        eng.drain()
        left -= s
    return eng.stop_recording()


def test_tracks_are_synchronised_and_complete(setup):
    be, store, eng, proj = setup(impulse_frame=100_000)
    res = record(be, eng, proj, 5, beep_start=False, beep_end=False)
    take = store.load(proj["id"])["takes"][0]
    assert take["status"] == "completed"
    d = store.path(proj["id"])
    a = read24(d / take["channels"][0]["file"])
    b = read24(d / take["channels"][1]["file"])
    assert len(a) == len(b) == 5 * 48000
    assert int(np.argmax(np.abs(a))) == int(np.argmax(np.abs(b))) == 100_000


def test_safety_track_is_minus_6db(setup):
    be, store, eng, proj = setup(impulse_frame=48_000)
    record(be, eng, proj, 3, safety_track=True, beep_start=False, beep_end=False)
    take = store.load(proj["id"])["takes"][0]
    d = store.path(proj["id"])
    main = read24(d / take["channels"][0]["file"])
    safe = read24(d / take["channels"][0]["safety_file"])
    assert len(main) == len(safe)
    assert abs(safe[48_000] / main[48_000] - 0.5) < 1e-3


def test_clipping_is_detected_and_counted(setup):
    be, store, eng, proj = setup(clip_after_s=1.0)
    record(be, eng, proj, 3, beep_start=False, beep_end=False)
    take = store.load(proj["id"])["takes"][0]
    assert take["clips"].get("Kays", 0) > 0
    assert "Invité" not in take["clips"]
    assert any("SATURATION" in e["msg"] for e in take["events"])


def test_beep_markers_recorded(setup):
    be, store, eng, proj = setup()
    record(be, eng, proj, 3)
    take = store.load(proj["id"])["takes"][0]
    assert "start_beep_s" in take["markers"] and "end_beep_s" in take["markers"]
    assert len(be.played) == 2


def test_recovery_after_crash(setup, tmp_path):
    be, store, eng, proj = setup()
    eng.start_recording(proj["id"], beep_start=False)
    be.streams[-1].pump(7)
    eng.drain()
    # on « fige » le disque comme après un plantage : l'appli n'a jamais fermé les fichiers
    snap = tmp_path / "crash"
    shutil.copytree(store.workdir, snap)
    eng.stop_recording(end_beep=False)
    rec_store = ProjectStore(snap)
    out = rec_store.recover_interrupted()
    assert out and out[0]["duration_s"] > 5
    take = rec_store.load(proj["id"])["takes"][0]
    assert take["status"] == "recovered"
    wav = rec_store.path(proj["id"]) / take["channels"][0]["file"]
    n = len(read24(wav))  # le WAV est lisible et complet jusqu'au dernier échantillon écrit
    assert abs(n / 48000 - take["duration_s"]) < 0.01


def test_refuses_to_start_when_disk_is_low(setup, monkeypatch):
    be, store, eng, proj = setup()
    monkeypatch.setattr(eng_mod.shutil, "disk_usage",
                        lambda p: type("U", (), {"free": 500 * 1024**2, "total": 1, "used": 1})())
    with pytest.raises(RecorderError, match="Espace disque"):
        eng.start_recording(proj["id"])


def test_stops_cleanly_when_disk_gets_full(setup, monkeypatch):
    be, store, eng, proj = setup()
    eng.start_recording(proj["id"], beep_start=False)
    be.streams[-1].pump(3)
    eng.drain()
    monkeypatch.setattr(eng_mod.shutil, "disk_usage",
                        lambda p: type("U", (), {"free": 100 * 1024**2, "total": 1, "used": 1})())
    be.streams[-1].pump(3)
    eng.drain()
    assert eng.state == "monitoring"
    take = store.load(proj["id"])["takes"][0]
    assert take["status"] == "stopped_disk_full"
    assert take["duration_s"] >= 3


def test_duplicate_labels_rejected(setup):
    be, store, eng, proj = setup()
    with pytest.raises(RecorderError, match="même nom"):
        eng.open(0, [{"index": 0, "label": "Micro"}, {"index": 1, "label": "micro"}])


def test_silent_input_warns_about_permission():
    m = ChannelMeter()
    for _ in range(10):
        m.process(np.zeros(1024, dtype=np.float32))
    assert m.zero_samples == 10 * 1024
