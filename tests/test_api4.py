import os
import time

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"
from fastapi.testclient import TestClient

from podstudio.server import create_app
from podstudio.transcribe.backends import FakeTranscriber
from synth import make_rush_video, rush_script


def wait_kind(c, pid, kind, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.4)
    raise TimeoutError


def test_rush_api_flow_and_brand(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    a, m = rush_script(total=20.0, seconds_of=((0.5, 3.5), (5.1, 9.1), (11.1, 14.1), (15.5, 19.0)))
    vid = tmp_path / "rush.mp4"
    make_rush_video(vid, a, m, 20.0)
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"), transcriber=FakeTranscriber())
    with TestClient(app) as c:
        # marque : validation en français, puis enregistrement
        bad = c.put("/api/brand", json={"brand": {"colors": {"accent": "jaune"}}})
        assert bad.status_code == 400 and "invalide" in bad.json()["detail"]
        b = c.get("/api/brand").json()["brand"]
        b["colors"]["accent"] = "#00FFAA"
        assert c.put("/api/brand", json={"brand": b}).json()["brand"]["colors"]["accent"] == "#00FFAA"
        pid = c.post("/api/projects", json={"name": "Rush API"}).json()["id"]
        # sans transcription : message clair
        c.post(f"/api/projects/{pid}/import", json={"paths": [str(vid)]})
        r = c.post(f"/api/projects/{pid}/rush/plan", json={"settings": {}})
        assert r.status_code == 400 and "transcrit" in r.json()["detail"]
        c.post(f"/api/projects/{pid}/analyze", json={"language": "fr"})
        assert wait_kind(c, pid, "analyse")["status"] == "done"
        plan = c.post(f"/api/projects/{pid}/rush/plan", json={"settings": {"cuts": {"max_pause_s": 0.5}}}).json()
        assert plan["stats"]["cuts"] >= 2 and plan["stats"]["final_s"] < plan["stats"]["original_s"]
        r = c.post(f"/api/projects/{pid}/rush/render", json={"settings": {"formats": ["9:16"], "quality": "standard", "zoom_pct": 0}})
        assert r.status_code == 200
        j = wait_kind(c, pid, "rush")
        assert j["status"] == "done", j
        st = c.get(f"/api/projects/{pid}/rush").json()
        assert st["result"]["files"]["9:16"].endswith("rush-9x16.mp4") and "rush-9x16.mp4" in st["files"]
        f = c.get(f"/api/projects/{pid}/export-file/rush-9x16.mp4")
        assert f.status_code == 200 and len(f.content) > 50_000
        assert c.get(f"/api/projects/{pid}/export-file/..%2Fproject.json").status_code == 404
        assert c.get("/rush").status_code == 200
