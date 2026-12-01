import json
import os
import time

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"
import pytest
from fastapi.testclient import TestClient

from fake_anthropic import FakeAnthropic, message
from podstudio.clips import service as CS
from podstudio.server import create_app
from scenario import build_single_show

KEY = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def wait_kind(c, pid, kind, timeout=400):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.4)
    raise TimeoutError


def test_clips_api_flow_with_claude_and_without(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    store, pid = build_single_show(tmp_path / "show", seconds=34.0)
    sents, words = CS.sentences_of(store, pid)
    assert len(sents) >= 4
    body = json.dumps({"clips": [
        {"start_id": 0, "end_id": 2, "title": "Mon conseil n°1", "hook": sents[0]["text"], "category": "conseil", "score": 92,
         "reason": "Conseil clair et chute.", "keywords": [words[0]["w"]]},
        {"start_id": 3, "end_id": min(5, len(sents) - 1), "title": "Un chiffre qui surprend", "hook": sents[3]["text"], "category": "chiffre",
         "score": 61, "reason": "Chiffre.", "keywords": []}]})
    srv = FakeAnthropic([(200, message(body, usage=(2345, 321)), None)])
    monkeypatch.setenv("PODSTUDIO_ANTHROPIC_BASE_URL", srv.url)
    app = create_app(fake_audio=True, workdir=str(store.workdir))
    try:
        with TestClient(app) as c:
            # --- clé : jamais renvoyée en clair, format contrôlé
            st = c.get("/api/settings/claude").json()
            assert st["configured"] is False and "claude-opus-5-5" in st["models"] and st["model"] == "claude-opus-5-5"
            assert c.put("/api/settings/claude", json={"api_key": "pas-une-cle"}).status_code == 400
            r = c.put("/api/settings/claude", json={"api_key": KEY, "model": "claude-sonnet-5-5"})
            assert r.status_code == 200 and r.json()["configured"] and r.json()["model"] == "claude-sonnet-5-5"
            assert KEY not in r.text and KEY not in c.get("/api/settings/claude").text
            f = tmp_path / "home" / "secrets.json"
            assert oct(f.stat().st_mode & 0o777) == "0o600"
            assert c.post("/api/settings/claude/test").json()["ok"] is True
            # --- Claude : trouver les moments forts
            r = c.post(f"/api/projects/{pid}/clips/find", json={"settings": {"mode": "claude", "model": "claude-sonnet-5-5", "count": 5, "min_s": 10, "max_s": 25}})
            assert r.status_code == 200
            j = wait_kind(c, pid, "clips-find")
            assert j["status"] == "done", j
            st = c.get(f"/api/projects/{pid}/clips").json()
            assert "preview" in st and st["preview"] is None          # pas d'aperçu sans proxy
            assert 1 <= len(st["items"]) <= 2 and st["engine"] == "claude" and st["usage"]["input_tokens"] == 2345 and st["sentences"]
            top = st["items"][0]
            assert top["title"] == "Mon conseil n°1" and top["score"] == 92 and 10 <= top["dur"] <= 25 and top["status"] == "pending"
            req = [q for q in srv.requests if "claude-sonnet-5-5" in json.dumps(q["body"].get("model", ""))]
            assert req and "Bearer " + KEY == req[-1]["headers"]["authorization"]
            # --- validation : approuver, renommer, ajuster les bornes (limites contrôlées en français)
            cid = top["id"]
            assert c.patch(f"/api/projects/{pid}/clips/{cid}", json={"status": "approved", "title": "  Mon titre  "}).json()["title"] == "Mon titre"
            moved = c.patch(f"/api/projects/{pid}/clips/{cid}", json={"sb": top["sb"] + 1}).json()
            assert moved["b"] > top["b"] and moved["edited"] and moved["dur"] > top["dur"]
            bad = c.patch(f"/api/projects/{pid}/clips/{cid}", json={"sa": 5, "sb": 1})
            assert bad.status_code == 400 and "Bornes invalides" in bad.json()["detail"]
            assert c.post(f"/api/projects/{pid}/clips/bulk", json={"action": "bogus"}).status_code == 400
            # --- export des clips approuvés
            assert c.post(f"/api/projects/{pid}/clips/export", json={"settings": {"engine": "ffmpeg", "quality": "standard"}}).status_code == 200
            j = wait_kind(c, pid, "clips-export")
            assert j["status"] == "done", j
            ex = c.get(f"/api/projects/{pid}/clips").json()["exports"]
            assert len(ex) == 1 and ex[0]["size"] == [1080, 1920] and abs(ex[0]["audio"]["lufs"] + 14) <= 0.6
            name = ex[0]["file"].split("/")[-1]
            assert c.get(f"/api/projects/{pid}/clip-file/{name}").status_code == 200
            assert c.get(f"/api/projects/{pid}/clip-file/..%2Fproject.json").status_code == 404
            # --- sans IA : marche sans clé
            c.put("/api/settings/claude", json={"clear": True})
            assert c.get("/api/settings/claude").json()["configured"] is False
            c.post(f"/api/projects/{pid}/clips/find", json={"settings": {"mode": "heuristique", "count": 3, "min_s": 10, "max_s": 25}})
            j = wait_kind(c, pid, "clips-find")
            assert j["status"] == "done", j
            assert c.get(f"/api/projects/{pid}/clips").json()["engine"] == "heuristique"
            # --- Claude sans clé : message clair
            c.post(f"/api/projects/{pid}/clips/find", json={"settings": {"mode": "claude"}})
            j = wait_kind(c, pid, "clips-find")
            assert j["status"] == "failed" and "clé API" in j["error"]
            # --- export sans clip approuvé
            c.post(f"/api/projects/{pid}/clips/bulk", json={"action": "reset"})
            c.post(f"/api/projects/{pid}/clips/export", json={"settings": {"engine": "ffmpeg"}})
            j = wait_kind(c, pid, "clips-export")
            assert j["status"] == "failed" and "Aucun clip approuvé" in j["error"]
            assert c.get("/clips").status_code == 200
    finally:
        srv.close()
