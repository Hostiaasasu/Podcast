import time

from fastapi.testclient import TestClient

from podstudio.server import create_app
from podstudio.transcribe.backends import FakeTranscriber
from synth import speech_like, write_wav24


def wait_job(c, pid, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/projects/{pid}/jobs").json()[0]
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.2)
    raise TimeoutError


def test_phase2_api_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    d = tmp_path / "src"; d.mkdir()
    write_wav24(d / "kays.wav", speech_like(90, seed=1)); write_wav24(d / "hugo.wav", speech_like(90, seed=2))
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"), transcriber=FakeTranscriber())
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "Ép"}).json()["id"]
        r = c.post(f"/api/projects/{pid}/import", json={"paths": [str(d)]}).json()
        assert len(r["added"]) == 2 and not r["errors"]
        assert c.post(f"/api/projects/{pid}/import", json={"paths": [str(d)]}).json()["skipped"]   # pas de doublon
        assert c.put("/api/glossary", json={"text": "Hostiaa\nLyon = lion"}).json()["terms"] == 2
        assert c.post(f"/api/projects/{pid}/analyze", json={"language": "fr"}).status_code == 200
        assert wait_job(c, pid)["status"] == "done"
        t = c.get(f"/api/projects/{pid}/transcript").json()
        assert t["n_words"] > 50 and len(t["speakers"]) == 2
        first = t["segments"][0]
        # glossaire appliqué automatiquement : « hostia » -> « Hostiaa »
        txt = " ".join(w["w"] for s in t["segments"] for w in s["words"])
        assert "Hostiaa" in txt and "hostia " not in txt.replace("Hostiaa", "")
        # édition d'une ligne, correction globale, annuler
        assert c.post(f"/api/projects/{pid}/transcript/line", json={"a": first["a"], "b": first["b"], "text": "Bonjour tout le monde"}).status_code == 200
        r = c.post(f"/api/projects/{pid}/transcript/replace", json={"find": "marché", "replace": "marchés", "add_to_glossary": True}).json()
        assert r["count"] >= 1 and r["glossary_updated"]
        assert "marché = marché" not in c.get("/api/glossary").json()["text"] and "marchés = marché" in c.get("/api/glossary").json()["text"]
        assert c.post(f"/api/projects/{pid}/transcript/undo").status_code == 200
        t2 = c.get(f"/api/projects/{pid}/transcript").json()
        assert " ".join(w["w"] for w in t2["segments"][0]["words"]).startswith("Bonjour tout le monde")
        srt = c.get(f"/api/projects/{pid}/export?fmt=srt")
        assert srt.status_code == 200 and "-->" in srt.text
        assert c.get(f"/api/projects/{pid}/export?fmt=xyz").status_code == 400
        assert c.get("/studio").status_code == 200


def test_errors_in_french_without_media(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"), transcriber=FakeTranscriber())
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "Vide"}).json()["id"]
        c.post(f"/api/projects/{pid}/analyze", json={})
        j = wait_job(c, pid)
        assert j["status"] == "failed" and "Importe d'abord" in j["error"]
        assert c.get(f"/api/projects/{pid}/transcript").status_code == 404
        r = c.post(f"/api/projects/{pid}/import", json={"paths": [str(tmp_path / "rien")]}).json()
        assert r["errors"]
