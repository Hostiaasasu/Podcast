import os
import time

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"
import pytest
from fastapi.testclient import TestClient

from podstudio import auto as AUTO, brand as BR
from podstudio.clips import service as CS
from podstudio.media import MediaError
from podstudio.server import create_app
from scenario import build_multicam_show, build_single_show


def wait_kind(c, pid, kind, timeout=500):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.5)
    raise TimeoutError


def test_plan_of():
    mic = {"role": "mic"}; cam = {"role": "camera"}
    assert AUTO.plan_of({"media": []})["ready"] is False
    assert AUTO.plan_of({"media": [mic, cam, cam]})["video"] == "multicam"
    assert AUTO.plan_of({"media": [cam]})["video"] == "rush"
    p = AUTO.plan_of({"media": [mic]})
    assert p["video"] is None and p["steps"] == ["analyse", "audio", "clips", "texts"]


def test_brand_defaults_are_hosticast(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    b = BR.load_brand()
    assert b["colors"]["primary"] == "#FF4F6E" and b["colors"]["dark"] == "#17102E" and b["font"] == "Archivo"
    assert BR.font_file(b).is_file() and BR.font_file(b).name == "Archivo-ExtraBold.ttf"
    for n in ("Archivo-Light", "Archivo-ExpandedBlack", "InstrumentSerif-Italic"):
        assert BR.asset_font(n).is_file()
    from podstudio.rush import subs
    words = [{"w": "Bonjour", "start": 0.0, "end": 0.5}, {"w": "tout", "start": 0.5, "end": 0.8}, {"w": "le", "start": 0.8, "end": 1.0}]
    ass = subs.build_ass(words, b, 1080, 1920)
    assert "Archivo" in ass and "6E4FFF" in ass.upper()            # corail #FF4F6E en ordre BGR dans l'ASS


def test_auto_episode_multicam_and_failure_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    store, pid = build_multicam_show(tmp_path / "show")
    real = CS.find_clips

    def boom(*a, **k):
        raise MediaError("Panne simulée des clips.")
    monkeypatch.setattr(CS, "find_clips", boom)
    app = create_app(fake_audio=True, fake_transcriber=True, workdir=str(store.workdir))
    with TestClient(app) as c:
        st = c.get(f"/api/projects/{pid}/auto").json()
        assert st["plan"]["video"] == "multicam" and st["has_key"] is False
        assert c.post(f"/api/projects/{pid}/auto", json={"options": {"claude": True}}).status_code == 200
        j = wait_kind(c, pid, "auto")
        assert j["status"] == "done", j
        steps = c.get(f"/api/projects/{pid}/auto").json()["steps"]
        assert {k: v["status"] for k, v in steps.items()} == {"analyse": "done", "audio": "done", "video": "done", "clips": "failed", "texts": "done"}
        assert "Panne simulée" in steps["clips"]["message"]             # l'échec est expliqué, les étapes suivantes ont tourné
        ex = os.listdir(store.path(pid) / "exports")
        assert any(f.endswith(".mp4") for f in ex) and (store.path(pid) / "audio" / "final.wav").exists()
        assert c.get("/brand-logo").status_code == 204                   # pas de logo : en-tête sans image
        for page in ("/episode", "/clips", "/publish", "/studio", "/audio", "/rush", "/multicam", "/"):
            r = c.get(page)
            assert r.status_code == 200 and "/static/fonts" not in r.text and "hosticast" in r.text and 'href="/episode"' in r.text, page
        assert c.get("/static/fonts/Archivo-VF.ttf").status_code == 200


def test_auto_empty_episode_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    store, pid = build_single_show(tmp_path / "show")
    pid2 = store.create("Vide")["id"]
    app = create_app(fake_audio=True, fake_transcriber=True, workdir=str(store.workdir))
    with TestClient(app) as c:
        r = c.post(f"/api/projects/{pid2}/auto", json={"options": {}})
        assert r.status_code == 400 and "Importe d'abord" in r.json()["detail"]
