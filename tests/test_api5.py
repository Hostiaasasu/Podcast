import os
import time

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"
from fastapi.testclient import TestClient

from podstudio.server import create_app
from podstudio.transcribe.backends import FakeTranscriber
from synth import make_cam_video, voice, warp, write_wav24
import numpy as np


def wait_kind(c, pid, kind, timeout=400):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.5)
    raise TimeoutError


def test_multicam_api_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    SR = 48000
    A, B, T = [(1.0, 7.0), (12.0, 17.0)], [(7.5, 11.5), (17.5, 21.0)], 24.0
    va, vb = voice(A, T, seed=1), voice(B, T, seed=7)
    rng = np.random.default_rng(0)
    n = lambda: (rng.standard_normal(len(va)) * 0.001).astype(np.float32)
    ma, mb = va + 0.035 * vb + n(), 0.35 * vb + 0.1 * va + n()
    src = tmp_path / "src"; src.mkdir()
    write_wav24(src / "kays.wav", ma); write_wav24(src / "hugo.wav", mb)
    sp = sorted(A + B)
    for name, color, off, mix in (("large.mp4", "0x00A000", 2.0, ma + mb), ("serre-kays.mp4", "0xC80000", 0.5, ma + 0.3 * mb),
                                  ("serre-hugo.mp4", "0x0000C8", 1.0, mb + 0.3 * ma)):
        make_cam_video(src / name, warp(mix, off, 1.0, noise=0.002, gain=0.8), T + off + 3, color, sp, off, 1.0)
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"), transcriber=FakeTranscriber())
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "MC"}).json()["id"]
        c.post(f"/api/projects/{pid}/import", json={"paths": [str(src)]})
        st = c.get(f"/api/projects/{pid}/multicam").json()
        assert len(st["cameras"]) == 3 and st["plan"] is None
        # sans synchro : message clair
        r = c.post(f"/api/projects/{pid}/multicam/plan", json={"settings": {}})
        assert r.status_code == 400
        c.post(f"/api/projects/{pid}/analyze", json={"language": "fr"})
        assert wait_kind(c, pid, "analyse")["status"] == "done"
        st = c.get(f"/api/projects/{pid}/multicam").json()
        assert all(x["sync"]["ok"] for x in st["cameras"]) and st["setup"]["wide"] and len(st["setup"]["close"]) == 2   # rôles devinés
        # rôle invalide refusé
        cid = st["cameras"][0]["id"]
        assert c.patch(f"/api/projects/{pid}/media/{cid}", json={"shot": {"kind": "bizarre"}}).status_code == 400
        plan = c.post(f"/api/projects/{pid}/multicam/plan", json={"settings": {"director": {"zoom_pct": 0}}}).json()
        assert plan["stats"]["shots"] >= 3 and plan["zooms"] == []
        # correction manuelle : un trou est refusé en français, une correction valide est enregistrée
        sh = plan["shots"]
        bad = c.put(f"/api/projects/{pid}/multicam/shots", json={"shots": [sh[0], dict(sh[1], a=sh[1]["a"] + 1.0)]})
        assert bad.status_code == 400 and "trou" in bad.json()["detail"]
        wide = st["setup"]["wide"]
        edited = [dict(s) for s in sh]; edited[0]["cam"] = wide
        ok = c.put(f"/api/projects/{pid}/multicam/shots", json={"shots": edited})
        assert ok.status_code == 200 and ok.json()["shots"][0]["cam"] == wide and ok.json()["manual"]
        # export de la ligne de temps avant rendu : message clair ; puis rendu complet
        assert c.post(f"/api/projects/{pid}/multicam/timeline").status_code == 400
        assert c.post(f"/api/projects/{pid}/multicam/render", json={"settings": {"resolution": "720p", "quality": "standard"}}).status_code == 200
        j = wait_kind(c, pid, "multicam")
        assert j["status"] == "done", j
        files = c.get(f"/api/projects/{pid}/multicam").json()["files"]
        assert {"multicam-16x9.mp4", "multicam.edl", "multicam.fcpxml"} <= set(files)
        for f in ("multicam-16x9.mp4", "multicam.edl", "multicam.fcpxml"):
            assert c.get(f"/api/projects/{pid}/export-file/{f}").status_code == 200
        assert c.post(f"/api/projects/{pid}/multicam/timeline").status_code == 200       # maintenant possible
        assert c.get("/multicam").status_code == 200
