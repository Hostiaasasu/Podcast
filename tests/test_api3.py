import time

from fastapi.testclient import TestClient

from podstudio.server import create_app
from synth import dialogue, write_wav24


def wait_kind(c, pid, kind, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.3)
    raise TimeoutError


def test_audio_api_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    d = tmp_path / "src"; d.mkdir()
    a, b, *_ = dialogue(40, seed=5)
    write_wav24(d / "kays.wav", a); write_wav24(d / "hugo.wav", b)
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"))
    with TestClient(app) as c:
        pre = c.get("/api/audio/presets").json()
        assert "Podcast pro" in pre["builtin"] and pre["defaults"]["target_lufs"] == -16.0
        pid = c.post("/api/projects", json={"name": "Aud"}).json()["id"]
        c.post(f"/api/projects/{pid}/import", json={"paths": [str(d)]})
        s = c.get(f"/api/projects/{pid}/audio").json()
        assert len(s["mics"]) == 2 and s["result"] is None
        # préréglage personnel
        assert c.put("/api/audio/presets", json={"name": "Podcast pro", "settings": {}}).status_code == 400
        assert c.put("/api/audio/presets", json={"name": "Mon son", "settings": {"denoise_db": 6}}).status_code == 200
        assert "Mon son" in c.get("/api/audio/presets").json()["user"]
        # aperçu
        r = c.post(f"/api/projects/{pid}/audio/preview", json={"settings": pre["builtin"]["Podcast pro"], "start": 5, "duration": 15})
        assert r.status_code == 200
        j = wait_kind(c, pid, "preview")
        assert j["status"] == "done", j
        for n in ("preview-before.m4a", "preview-after.m4a"):
            f = c.get(f"/api/projects/{pid}/audio/file/{n}")
            assert f.status_code == 200 and len(f.content) > 10_000
        # traitement complet
        assert c.post(f"/api/projects/{pid}/audio/process", json={"settings": pre["builtin"]["Podcast pro"]}).status_code == 200
        j = wait_kind(c, pid, "audio")
        assert j["status"] == "done", j
        res = c.get(f"/api/projects/{pid}/audio").json()
        assert abs(res["result"]["lufs"] + 16) <= 0.3 and "final.wav" in res["files"]
        # sécurité : pas de traversée de dossier ; réglage invalide refusé en français
        assert c.get(f"/api/projects/{pid}/audio/file/..%2Fproject.json").status_code == 404
        assert c.get(f"/api/projects/{pid}/audio/file/secret.txt").status_code == 404
        assert c.get("/audio").status_code == 200
        bad = c.post(f"/api/projects/{pid}/audio/process", json={"settings": {"hp_hz": "abc"}})
        assert bad.status_code == 400 and "invalide" in bad.json()["detail"]
