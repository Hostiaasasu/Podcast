"""Serveur web local (FastAPI) : API + interface."""
from __future__ import annotations

import asyncio
import platform
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import load_config, save_config
from .project import ProjectError, ProjectStore
from .recorder.backends import BackendUnavailable, get_backend
from .recorder.engine import Engine, RecorderError

WEB = Path(__file__).parent / "web"


class ChannelIn(BaseModel):
    index: int
    label: str = ""


class OpenIn(BaseModel):
    device_id: int
    channels: list[ChannelIn]


class ProjectIn(BaseModel):
    name: str


class StartIn(BaseModel):
    project_id: str
    safety_track: bool = False
    beep_start: bool = True
    beep_end: bool = True
    beep_output: int | None = None


class StepIn(BaseModel):
    kind: str  # silence | speech
    mic: int | None = None
    seconds: float = 3.0


class ConfigIn(BaseModel):
    workdir: str


def _err(e: Exception, code: int = 400):
    raise HTTPException(status_code=code, detail=str(e))


def create_app(fake_audio: bool = False, backend=None, workdir: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg = load_config()
        wd = Path(workdir or cfg["workdir"]).expanduser()
        app.state.store = ProjectStore(wd)
        app.state.backend_error = None
        be = backend
        if be is None:
            try:
                be = get_backend(fake_audio)
            except BackendUnavailable as e:
                app.state.backend_error = str(e)
        app.state.backend = be
        app.state.engine = Engine(be, app.state.store) if be else None
        app.state.recovered = []
        try:
            app.state.recovered = app.state.store.recover_interrupted()
        except Exception:  # noqa: BLE001
            pass
        app.state.clients = set()
        task = asyncio.create_task(_broadcast(app))
        yield
        task.cancel()
        if app.state.engine:
            app.state.engine.shutdown()

    app = FastAPI(title="PodStudio", version=__version__, lifespan=lifespan)

    async def _broadcast(app: FastAPI):
        while True:
            eng = app.state.engine
            clients = list(app.state.clients)
            if eng and eng.state != "idle" and clients:
                snap = eng.snapshot()
                for ws in clients:
                    try:
                        await ws.send_json(snap)
                    except Exception:  # noqa: BLE001
                        app.state.clients.discard(ws)
                await asyncio.sleep(0.05)
            else:
                await asyncio.sleep(0.3)

    def engine() -> Engine:
        if app.state.engine is None:
            raise HTTPException(503, app.state.backend_error or "Audio indisponible.")
        return app.state.engine

    @app.get("/api/health")
    def health():
        return {"version": __version__, "platform": platform.platform(), "machine": platform.machine(),
                "python": sys.version.split()[0], "backend_error": app.state.backend_error,
                "fake_audio": bool(app.state.backend and app.state.backend.name == "fake"),
                "recovered": app.state.recovered}

    @app.get("/api/config")
    def get_config():
        return {"workdir": str(app.state.store.workdir)}

    @app.put("/api/config")
    def put_config(body: ConfigIn):
        store = ProjectStore(Path(body.workdir))
        try:
            store.ensure_workdir()
        except ProjectError as e:
            _err(e)
        cfg = load_config()
        cfg["workdir"] = str(store.workdir)
        save_config(cfg)
        app.state.store = store
        if app.state.engine:
            app.state.engine.store = store
        return {"workdir": str(store.workdir)}

    @app.get("/api/devices")
    def devices():
        eng = engine()
        be = app.state.backend
        return {"inputs": be.list_inputs(), "outputs": be.list_outputs(),
                "default_output": be.default_output_id()}

    @app.post("/api/audio/open")
    async def audio_open(body: OpenIn):
        try:
            await run_in_threadpool(engine().open, body.device_id, [c.model_dump() for c in body.channels])
        except RecorderError as e:
            _err(e)
        return {"ok": True}

    @app.post("/api/audio/close")
    def audio_close():
        try:
            engine().close()
        except RecorderError as e:
            _err(e)
        return {"ok": True}

    @app.post("/api/audio/reset-clips")
    def reset_clips():
        engine().reset_clips()
        return {"ok": True}

    @app.post("/api/test/step")
    async def test_step(body: StepIn):
        try:
            return await run_in_threadpool(engine().test_step, body.kind, body.mic, body.seconds)
        except RecorderError as e:
            _err(e)

    @app.get("/api/test/report")
    def test_report():
        try:
            return engine().test_report()
        except RecorderError as e:
            _err(e)

    @app.post("/api/test/reset")
    def test_reset():
        engine().reset_test()
        return {"ok": True}

    @app.get("/api/projects")
    def projects():
        return app.state.store.list()

    @app.post("/api/projects")
    def create_project(body: ProjectIn):
        try:
            return app.state.store.create(body.name)
        except ProjectError as e:
            _err(e)

    @app.get("/api/projects/{pid}")
    def get_project(pid: str):
        try:
            data = app.state.store.load(pid)
            data["path"] = str(app.state.store.path(pid))
            return data
        except ProjectError as e:
            _err(e, 404)

    @app.post("/api/projects/{pid}/reveal")
    def reveal(pid: str):
        try:
            p = app.state.store.path(pid)
        except ProjectError as e:
            _err(e, 404)
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        return {"path": str(p)}

    @app.post("/api/record/start")
    async def record_start(body: StartIn):
        try:
            return await run_in_threadpool(engine().start_recording, body.project_id, body.safety_track,
                                           body.beep_start, body.beep_end, body.beep_output)
        except RecorderError as e:
            _err(e)

    @app.post("/api/record/stop")
    async def record_stop():
        try:
            return await run_in_threadpool(engine().stop_recording)
        except RecorderError as e:
            _err(e)

    @app.websocket("/ws")
    async def ws(ws: WebSocket):
        await ws.accept()
        app.state.clients.add(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            app.state.clients.discard(ws)

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
