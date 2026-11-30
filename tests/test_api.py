import time

from fastapi.testclient import TestClient

from podstudio.server import create_app


def test_full_flow_through_api(tmp_path):
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"))
    with TestClient(app) as c:
        assert c.get("/api/health").json()["fake_audio"] is True
        dev = c.get("/api/devices").json()
        assert dev["inputs"][0]["max_input_channels"] == 2
        eng = app.state.engine
        eng.start_beep_delay, eng.beep_settle = 0.1, 0.1
        r = c.post("/api/audio/open", json={"device_id": 0, "channels": [
            {"index": 0, "label": "Kays"}, {"index": 1, "label": "Invité"}]})
        assert r.status_code == 200
        with c.websocket_connect("/ws") as ws:
            snap = ws.receive_json()
            assert [x["label"] for x in snap["channels"]] == ["Kays", "Invité"]
        for step in ({"kind": "silence", "seconds": 0.5},
                     {"kind": "speech", "mic": 0, "seconds": 1.0},
                     {"kind": "speech", "mic": 1, "seconds": 1.0}):
            assert c.post("/api/test/step", json=step).status_code == 200
        assert c.get("/api/test/report").json()["mics"][0]["label"] == "Kays"
        pid = c.post("/api/projects", json={"name": "Ép 1"}).json()["id"]
        assert c.post("/api/record/start", json={"project_id": pid}).status_code == 200
        time.sleep(1.5)
        stop = c.post("/api/record/stop").json()
        assert stop["status"] == "completed" and stop["duration_s"] > 1.0
        proj = c.get(f"/api/projects/{pid}").json()
        assert proj["takes"][0]["channels"][1]["label"] == "Invité"


def test_errors_are_in_french(tmp_path):
    app = create_app(fake_audio=True, workdir=str(tmp_path / "w"))
    with TestClient(app) as c:
        r = c.post("/api/record/start", json={"project_id": "x"})
        assert r.status_code == 400 and "carte son" in r.json()["detail"]
        assert c.post("/api/projects", json={"name": "  "}).status_code == 400
