"""Serveur web local (FastAPI) : API + interface."""
from __future__ import annotations

import asyncio
import os
import platform
import re
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import load_config, save_config
from .project import ProjectError, ProjectStore
from .recorder.backends import BackendUnavailable, get_backend
from .recorder.engine import Engine, RecorderError
from . import importer, transcript as T
from .hardware import choose_profile, describe, detect
from .jobs import JobManager
from .media import MediaError
from .pipeline import glossary_path, load_glossary, run_pipeline
from .audio import master as AM, process as AP
from . import brand as BR
from .rush import render as RR
from .multicam import director as MD, render as MR
from .clips import render as CR, select as CSEL, service as CS
from . import secrets as SECRETS
from . import auto as AUTO, archive as ARC
from .publish import pack as PK, service as PS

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


class ImportIn(BaseModel):
    paths: list[str]


class TakeIn(BaseModel):
    take_id: str | None = None


class MediaPatch(BaseModel):
    label: str | None = None
    role: str | None = None
    shot: dict | None = None        # rôle de caméra : {"kind": "wide"|"close"|"ignore", "speaker": "..."}


class AnalyzeIn(BaseModel):
    language: str = "fr"
    force: bool = False


class GlossaryIn(BaseModel):
    text: str


class LineIn(BaseModel):
    a: int
    b: int
    text: str


class ReplaceIn(BaseModel):
    find: str
    replace: str
    whole_word: bool = True
    case_sensitive: bool = False
    add_to_glossary: bool = False


class SpeakerIn(BaseModel):
    a: int
    b: int
    speaker: str


class AudioIn(BaseModel):
    settings: dict = {}


class PreviewIn(BaseModel):
    settings: dict = {}
    start: float = 0.0
    duration: float = 30.0


class PresetIn(BaseModel):
    name: str
    settings: dict


class RushIn(BaseModel):
    media_id: str | None = None
    settings: dict = {}


class ShotsIn(BaseModel):
    shots: list[dict]
    zooms: list[dict] | None = None


class ArchiveIn(BaseModel):
    dest: str = ""
    delete_local: bool = True
    include_imported: bool = True
    delete_imported: bool = False


class AutoIn(BaseModel):
    options: dict = {}


class FindClipsIn(BaseModel):
    settings: dict = {}


class TextsPatch(BaseModel):
    titles: list[str] | None = None
    title_idx: int | None = None
    description: str | None = None
    chapters: list[dict] | None = None
    show_notes: list[str] | None = None
    hashtags: list[str] | None = None
    quote: str | None = None


class ClipPatch(BaseModel):
    status: str | None = None
    title: str | None = None
    keywords: list[str] | None = None
    sa: int | None = None
    sb: int | None = None


class BulkIn(BaseModel):
    action: str
    min_score: int = 0


class ExportClipsIn(BaseModel):
    ids: list[str] | None = None
    settings: dict = {}


class ClaudeSettingsIn(BaseModel):
    api_key: str | None = None
    model: str | None = None
    clear: bool = False


class BrandIn(BaseModel):
    brand: dict


class ConfigIn(BaseModel):
    workdir: str


def _err(e: Exception, code: int = 400):
    raise HTTPException(status_code=code, detail=str(e))


def create_app(fake_audio: bool = False, backend=None, workdir: str | None = None,
               transcriber=None, fake_transcriber: bool = False, llm_factory=None) -> FastAPI:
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
        app.state.profile = choose_profile(detect())
        app.state.jobs = JobManager(app.state.store, app.state.profile.parallel_jobs)
        app.state.jobs.mark_interrupted()
        app.state.transcriber = transcriber
        task = asyncio.create_task(_broadcast(app))
        yield
        task.cancel()
        if app.state.engine:
            app.state.engine.shutdown()

    app = FastAPI(title="PodStudio", version=__version__, lifespan=lifespan)

    @app.exception_handler(MediaError)
    async def _media_error(request, exc):                 # une erreur « métier » non rattrapée reste un message lisible
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(ProjectError)
    async def _project_error(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": str(exc)}, status_code=400)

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

    # ------------------------------------------------------------------ phase 2
    def _tdir(pid: str) -> Path:
        try:
            return app.state.store.path(pid) / "transcript"
        except ProjectError as e:
            _err(e, 404)

    def _transcriber():
        if app.state.transcriber is None:
            if fake_transcriber:
                from .transcribe.backends import FakeTranscriber
                app.state.transcriber = FakeTranscriber()
            else:
                from .transcribe.backends import make_transcriber
                app.state.transcriber = make_transcriber(app.state.profile)
        return app.state.transcriber

    @app.get("/api/system")
    def system():
        return describe()

    @app.post("/api/projects/{pid}/pick")
    def pick(pid: str, kind: str = "files"):
        """Fenêtre de choix de fichiers macOS (le navigateur ne donne pas les chemins)."""
        if sys.platform != "darwin":
            raise HTTPException(501, "Sélecteur disponible sur Mac seulement : colle un chemin à la place.")
        what = "choose folder" if kind == "folder" else "choose file with multiple selections allowed"
        script = (f'set r to {what} with prompt "Choisis les fichiers à importer"\n'
                  'if class of r is list then\nset out to ""\nrepeat with f in r\n'
                  'set out to out & POSIX path of f & linefeed\nend repeat\nreturn out\nelse\nreturn POSIX path of r\nend if')
        p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        if p.returncode != 0:
            return {"paths": []}
        return {"paths": [l for l in p.stdout.splitlines() if l.strip()]}

    @app.post("/api/projects/{pid}/import")
    async def import_files(pid: str, body: ImportIn):
        try:
            return await run_in_threadpool(importer.import_paths, app.state.store, pid, body.paths)
        except ProjectError as e:
            _err(e, 404)

    @app.post("/api/projects/{pid}/import-take")
    async def import_take(pid: str, body: TakeIn):
        try:
            return await run_in_threadpool(importer.import_take, app.state.store, pid, body.take_id)
        except (ProjectError, MediaError) as e:
            _err(e)

    @app.patch("/api/projects/{pid}/media/{mid}")
    def patch_media(pid: str, mid: str, body: MediaPatch):
        if body.role and body.role not in ("camera", "mic", "music", "other"):
            _err(ValueError("Rôle inconnu."))

        def work(d):
            for m in d.get("media", []):
                if m["id"] == mid:
                    if body.label is not None:
                        m["label"] = body.label.strip() or m["label"]
                    if body.role:
                        m["role"] = body.role
                    if body.shot is not None:
                        if body.shot.get("kind") not in ("wide", "close", "ignore", None):
                            raise MediaError("Rôle de caméra inconnu.")
                        m["shot"] = body.shot or None
        try:
            app.state.store.mutate(pid, work)
        except ProjectError as e:
            _err(e, 404)
        except MediaError as e:
            _err(e)
        return {"ok": True}

    @app.delete("/api/projects/{pid}/media/{mid}")
    def delete_media(pid: str, mid: str):
        try:
            app.state.store.mutate(pid, lambda d: d.__setitem__("media", [m for m in d.get("media", []) if m["id"] != mid]))
        except ProjectError as e:
            _err(e, 404)
        return {"ok": True}

    @app.post("/api/projects/{pid}/analyze")
    def analyze(pid: str, body: AnalyzeIn):
        try:
            app.state.store.path(pid)
            tr = _transcriber()
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(
            pid, "analyse", lambda ctx: run_pipeline(ctx, store, pid, tr, body.language, body.force),
            "Analyse de l'épisode")

    @app.get("/api/projects/{pid}/jobs")
    def jobs(pid: str):
        try:
            return app.state.jobs.list(pid)
        except ProjectError as e:
            _err(e, 404)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        return {"ok": app.state.jobs.cancel(job_id)}

    @app.get("/api/glossary")
    def get_glossary():
        return {"text": T.glossary_to_text(load_glossary())}

    @app.put("/api/glossary")
    def put_glossary(body: GlossaryIn):
        from .util import atomic_write_json
        atomic_write_json(glossary_path(), T.parse_glossary(body.text))
        return {"ok": True, "terms": len(T.parse_glossary(body.text)["terms"])}

    def _load_t(pid: str) -> dict:
        t = T.load_json(_tdir(pid) / "transcript.json")
        if t is None:
            raise HTTPException(404, "Pas encore de transcription : lance l'analyse.")
        return t

    @app.get("/api/projects/{pid}/transcript")
    def get_transcript(pid: str):
        t = _load_t(pid)
        proj = app.state.store.load(pid)
        cams = [m for m in proj.get("media", []) if m["role"] == "camera"]
        sync = proj.get("sync", {})
        cam = next((m for m in cams if sync.get(m["id"], {}).get("ok")), cams[0] if cams else None)
        s = sync.get(cam["id"], {}) if cam else {}
        return {"segments": [dict(g, words=[{"w": w["w"], "g": w.get("g", False), "ov": w.get("ov", False)}
                                            for w in t["words"][g["a"]: g["b"] + 1]])
                             for g in T.build_segments(t["words"])],
                "speakers": t.get("speakers", []), "info": t.get("info", {}), "engine": t.get("engine"),
                "timebase": t.get("timebase"), "n_words": len(t["words"]),
                "preview": {"media_id": cam["id"], "offset_s": s.get("offset_s", 0.0), "scale": s.get("scale", 1.0),
                            "synced": bool(s.get("ok"))} if cam and t.get("timebase") == "mic" else
                           ({"media_id": cam["id"], "offset_s": 0.0, "scale": 1.0, "synced": True} if cam else None),
                "can_undo": (_tdir(pid) / "transcript.prev.json").exists()}

    def _save_t(pid: str, t: dict, words: list[dict]):
        t = dict(t, words=words)
        T.save_transcript(_tdir(pid), t)

    @app.post("/api/projects/{pid}/transcript/line")
    def edit_line(pid: str, body: LineIn):
        t = _load_t(pid)
        n = len(t["words"])
        if not (0 <= body.a <= body.b < n):
            _err(ValueError("Ligne introuvable (recharge la page)."))
        _save_t(pid, t, T.replace_range(t["words"], body.a, body.b, body.text))
        return {"ok": True}

    @app.post("/api/projects/{pid}/transcript/replace")
    def replace_all(pid: str, body: ReplaceIn):
        t = _load_t(pid)
        words, n = T.global_replace(t["words"], body.find, body.replace, body.whole_word, body.case_sensitive)
        if n:
            _save_t(pid, t, words)
        added = False
        if body.add_to_glossary and body.replace.strip():
            g = load_glossary()
            term = next((x for x in g["terms"] if x["term"] == body.replace.strip()), None)
            if term is None:
                term = {"term": body.replace.strip(), "variants": []}
                g["terms"].append(term)
            if body.find.strip() not in term["variants"]:
                term["variants"].append(body.find.strip())
            from .util import atomic_write_json
            atomic_write_json(glossary_path(), g)
            added = True
        return {"count": n, "glossary_updated": added}

    @app.post("/api/projects/{pid}/transcript/apply-glossary")
    def apply_gloss(pid: str):
        t = _load_t(pid)
        words, changes = T.apply_glossary(t["words"], load_glossary())
        if changes:
            _save_t(pid, t, words)
        return {"count": len(changes), "changes": changes[:50]}

    @app.post("/api/projects/{pid}/transcript/speaker")
    def set_speaker(pid: str, body: SpeakerIn):
        t = _load_t(pid)
        if not (0 <= body.a <= body.b < len(t["words"])):
            _err(ValueError("Ligne introuvable (recharge la page)."))
        words = [dict(w, spk=body.speaker) if body.a <= i <= body.b else w for i, w in enumerate(t["words"])]
        if body.speaker not in t.get("speakers", []):
            t = dict(t, speakers=list(t.get("speakers", [])) + [body.speaker])
        _save_t(pid, t, words)
        return {"ok": True}

    @app.post("/api/projects/{pid}/transcript/undo")
    def undo(pid: str):
        d = _tdir(pid)
        prev = T.load_json(d / "transcript.prev.json")
        if prev is None:
            _err(ValueError("Rien à annuler."))
        from .util import atomic_write_json
        atomic_write_json(d / "transcript.json", prev)
        (d / "transcript.prev.json").unlink(missing_ok=True)
        return {"ok": True}

    @app.get("/api/projects/{pid}/export")
    def export(pid: str, fmt: str = "srt", speakers: bool = False):
        t = _load_t(pid)
        if fmt == "srt":
            body, ext = T.to_srt(t["words"], show_speaker=speakers), "srt"
        elif fmt == "txt":
            body, ext = T.to_txt(t["words"]), "txt"
        else:
            raise HTTPException(400, "Format inconnu (srt ou txt).")
        out = app.state.store.path(pid) / "exports"
        out.mkdir(exist_ok=True)
        (out / f"transcription.{ext}").write_text(body, encoding="utf-8")
        return PlainTextResponse(body, headers={"Content-Disposition": f'attachment; filename="transcription.{ext}"'})

    @app.get("/api/projects/{pid}/proxy/{mid}")
    def proxy(pid: str, mid: str):
        proj = app.state.store.load(pid)
        m = next((m for m in proj.get("media", []) if m["id"] == mid), None)
        if not m:
            raise HTTPException(404, "Média introuvable.")
        f = app.state.store.work_dir(pid) / "proxies" / f"{m['id']}-{m['hash']}.mp4"
        if not f.exists():
            raise HTTPException(404, "Proxy pas encore généré : lance l'analyse.")
        return FileResponse(f, media_type="video/mp4")

    # ------------------------------------------------------------------ phase 3 : audio pro
    def _presets_file() -> Path:
        from .config import home_dir
        return home_dir() / "audio_presets.json"

    def _user_presets() -> dict:
        return T.load_json(_presets_file(), {}) or {}

    @app.get("/api/audio/presets")
    def audio_presets():
        return {"builtin": AP.PRESETS, "user": _user_presets(), "defaults": AP.DEFAULTS, "limits": AP.LIMITS}

    @app.put("/api/audio/presets")
    def save_preset(body: PresetIn):
        name = body.name.strip()
        if not name or name in AP.PRESETS:
            _err(ValueError("Choisis un autre nom (celui-ci est réservé ou vide)."))
        from .util import atomic_write_json
        try:
            clean = AP.normalize_settings(body.settings)
        except MediaError as e:
            _err(e)
        clean.pop("music", None)       # la musique dépend de l'épisode : pas dans un préréglage
        clean.pop("pan", None)
        u = _user_presets()
        u[name] = clean
        atomic_write_json(_presets_file(), u)
        return {"ok": True}

    @app.delete("/api/audio/presets/{name}")
    def delete_preset(name: str):
        from .util import atomic_write_json
        u = _user_presets()
        u.pop(name, None)
        atomic_write_json(_presets_file(), u)
        return {"ok": True}

    @app.get("/api/projects/{pid}/audio")
    def get_audio(pid: str):
        try:
            proj = app.state.store.load(pid)
        except ProjectError as e:
            _err(e, 404)
        a = proj.get("audio", {})
        adir = app.state.store.path(pid) / "audio"
        files = sorted(f.name for f in adir.glob("*.*") if f.suffix in (".wav", ".m4a")) if adir.exists() else []
        return {"settings": a.get("settings") or proj.get("audio_draft") or AP.normalize_settings(AP.PRESETS["Naturel (recommandé)"]),
                "result": a.get("result"), "files": files,
                "mics": [m for m in proj.get("media", []) if m["role"] == "mic"],
                "music": [m for m in proj.get("media", []) if m["role"] == "music"]}

    @app.post("/api/projects/{pid}/audio/process")
    def process_audio(pid: str, body: AudioIn):
        try:
            clean = AP.normalize_settings(body.settings)
            app.state.store.mutate(pid, lambda d: d.__setitem__("audio_draft", clean))
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(pid, "audio", lambda ctx: AM.run_audio(ctx, store, pid, clean),
                                     "Traitement audio de l'épisode")

    @app.post("/api/projects/{pid}/audio/preview")
    def preview_audio(pid: str, body: PreviewIn):
        try:
            clean = AP.normalize_settings(body.settings)
            app.state.store.mutate(pid, lambda d: d.__setitem__("audio_draft", clean))
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(pid, "preview", lambda ctx: AM.run_preview(ctx, store, pid, clean, body.start, body.duration),
                                     "Aperçu avant / après")

    @app.get("/api/projects/{pid}/audio/file/{name}")
    def audio_file(pid: str, name: str):
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(wav|m4a)", name):
            raise HTTPException(404, "Fichier introuvable.")
        try:
            f = app.state.store.path(pid) / "audio" / name
        except ProjectError as e:
            _err(e, 404)
        if not f.exists():
            raise HTTPException(404, "Fichier introuvable : lance le traitement.")
        return FileResponse(f, media_type="audio/wav" if f.suffix == ".wav" else "audio/mp4")

    # ------------------------------------------------------------------ phase 4 : rush simple + marque
    @app.get("/api/brand")
    def get_brand():
        return {"brand": BR.load_brand(), "defaults": BR.DEFAULT_BRAND}

    @app.put("/api/brand")
    def put_brand(body: BrandIn):
        try:
            return {"brand": BR.save_brand(body.brand)}
        except MediaError as e:
            _err(e)

    @app.post("/api/pick-file")
    def pick_file(kind: str = "font"):
        if sys.platform != "darwin":
            raise HTTPException(501, "Sélecteur disponible sur Mac seulement : colle un chemin à la place.")
        types = '{"ttf","otf"}' if kind == "font" else '{"png","jpg","jpeg"}'
        p = subprocess.run(["osascript", "-e", f'POSIX path of (choose file of type {types} with prompt "Choisis le fichier")'],
                           capture_output=True, text=True)
        return {"path": p.stdout.strip() if p.returncode == 0 else ""}

    @app.get("/api/rush/defaults")
    def rush_defaults():
        return {"defaults": RR.DEFAULTS, "qualities": RR.QUALITY, "formats": list(RR.FORMATS)}

    @app.get("/api/projects/{pid}/rush")
    def get_rush(pid: str):
        try:
            proj = app.state.store.load(pid)
        except ProjectError as e:
            _err(e, 404)
        r = proj.get("rush", {})
        adir = app.state.store.path(pid) / "exports"
        return {"cameras": [m for m in proj.get("media", []) if m["role"] == "camera"], "plan": r.get("edl"),
                "settings": r.get("settings") or RR.normalize({}), "result": r.get("result"),
                "files": sorted(f.name for f in adir.glob("*.mp4")) if adir.exists() else [],
                "has_transcript": (app.state.store.path(pid) / "transcript" / "transcript.json").exists()}

    @app.post("/api/projects/{pid}/rush/plan")
    async def rush_plan(pid: str, body: RushIn):
        class _Ctx:
            cancel = __import__("threading").Event()

            def progress(self, p, m=None):
                pass

            def check(self):
                pass
        try:
            return await run_in_threadpool(RR.plan_rush, _Ctx(), app.state.store, pid, body.media_id, body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)

    @app.post("/api/projects/{pid}/rush/render")
    def rush_render(pid: str, body: RushIn):
        try:
            app.state.store.path(pid)
            clean = RR.normalize(body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(pid, "rush", lambda ctx: RR.run_rush(ctx, store, pid, body.media_id, clean),
                                     "Montage automatique (rush)")

    @app.get("/api/projects/{pid}/export-file/{name}")
    def export_file(pid: str, name: str):
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(mp4|srt|txt|edl|fcpxml)", name):
            raise HTTPException(404, "Fichier introuvable.")
        try:
            f = app.state.store.path(pid) / "exports" / name
        except ProjectError as e:
            _err(e, 404)
        if not f.exists():
            raise HTTPException(404, "Fichier introuvable : lance le rendu.")
        return FileResponse(f, media_type="video/mp4" if f.suffix == ".mp4" else "text/plain")

    # ------------------------------------------------------------------ phase 5 : montage multicaméra
    @app.get("/api/projects/{pid}/multicam")
    def get_multicam(pid: str):
        try:
            proj = app.state.store.load(pid)
        except ProjectError as e:
            _err(e, 404)
        mc = proj.get("multicam", {})
        setup, used, todo = MR.camera_setup(proj)
        guessed = MR.guess_roles([m for m in proj.get("media", []) if m["role"] == "camera"],
                                 [m["label"] for m in proj.get("media", []) if m["role"] == "mic"])
        sync = proj.get("sync", {})
        work = app.state.store.work_dir(pid)
        cams = []
        for c in proj.get("media", []):
            if c["role"] != "camera":
                continue
            sy = sync.get(c["id"], {})
            cams.append({"id": c["id"], "label": c["label"], "name": c["name"], "duration": c["duration"],
                         "shot": c.get("shot"), "guess": guessed.get(c["id"]),
                         "sync": {"ok": bool(sy.get("ok")), "offset_s": sy.get("offset_s", 0.0), "scale": sy.get("scale", 1.0),
                                  "drift_ppm": sy.get("drift_ppm", 0.0)},
                         "proxy": (work / "proxies" / f"{c['id']}-{c['hash']}.mp4").exists()})
        adir = app.state.store.path(pid) / "exports"
        return {"cameras": cams, "speakers": [m["label"] for m in proj.get("media", []) if m["role"] == "mic"],
                "setup": setup, "unassigned": [c["id"] for c in todo], "plan": mc.get("plan"),
                "settings": mc.get("settings") or MR.normalize({}), "result": mc.get("result"),
                "defaults": {"director": MD.DEFAULTS, "limits": {}},
                "files": sorted(f.name for f in adir.glob("multicam*")) if adir.exists() else []}

    @app.post("/api/projects/{pid}/multicam/plan")
    async def multicam_plan(pid: str, body: AudioIn):
        class _Ctx:
            cancel = __import__("threading").Event()

            def progress(self, p, m=None):
                pass

            def check(self):
                pass
        try:
            return await run_in_threadpool(MR.plan_multicam, _Ctx(), app.state.store, pid, body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)

    @app.put("/api/projects/{pid}/multicam/shots")
    def multicam_shots(pid: str, body: ShotsIn):
        try:
            return MR.save_shots(app.state.store, pid, body.shots, body.zooms)
        except (ProjectError, MediaError) as e:
            _err(e)

    @app.post("/api/projects/{pid}/multicam/render")
    def multicam_render(pid: str, body: AudioIn):
        try:
            app.state.store.path(pid)
            clean = MR.normalize(body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(pid, "multicam", lambda ctx: MR.run_multicam(ctx, store, pid, clean),
                                     "Montage multicaméra")

    @app.post("/api/projects/{pid}/multicam/timeline")
    def multicam_timeline(pid: str):
        try:
            return MR.export_timeline(app.state.store, pid)
        except (ProjectError, MediaError) as e:
            _err(e)

    # ------------------------------------------------------------------ phase 6 : clips courts
    def _llm_factory():
        if llm_factory is not None:
            return llm_factory
        key, _ = SECRETS.get_api_key()
        if not key:
            return None
        return lambda model: CSEL.ClaudeSelector(key, model, base_url=os.environ.get("PODSTUDIO_ANTHROPIC_BASE_URL") or None)

    @app.get("/api/settings/claude")
    def get_claude():
        key, src = SECRETS.get_api_key()
        from .config import load_config
        model = load_config().get("claude_model", CSEL.DEFAULT_MODEL)
        return {"configured": bool(key or llm_factory), "source": src, "masked": SECRETS.mask(key), "model": model,
                "models": CSEL.MODELS}

    @app.put("/api/settings/claude")
    def put_claude(body: ClaudeSettingsIn):
        from .config import load_config, save_config
        try:
            if body.clear:
                SECRETS.clear_api_key()
            if body.api_key:
                SECRETS.set_api_key(body.api_key)
            if body.model:
                if body.model not in CSEL.MODELS:
                    raise ValueError("Modèle inconnu.")
                cfg = load_config()
                cfg["claude_model"] = body.model
                save_config(cfg)
        except ValueError as e:
            _err(e)
        return get_claude()

    @app.post("/api/settings/claude/test")
    async def test_claude():
        f = _llm_factory()
        if f is None:
            raise HTTPException(400, "Aucune clé API Claude enregistrée.")

        def ping():
            sel = f("claude-haiku-5-5")
            r = sel.client.messages.create(model="claude-haiku-5-5", max_tokens=16, messages=[{"role": "user", "content": "Réponds : ok"}])
            return {"ok": True, "model": r.model}
        try:
            return await run_in_threadpool(ping)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, CSEL._explain(e))

    def load_json_t(pid: str):
        return T.load_json(app.state.store.path(pid) / "transcript" / "transcript.json")

    @app.get("/api/projects/{pid}/clips")
    def get_clips(pid: str):
        try:
            st = CS.get_state(app.state.store, pid)
            try:
                sents, _ = CS.sentences_of(app.state.store, pid)
                st["sentences"] = [{"i": x["i"], "s": round(x["start"], 2), "e": round(x["end"], 2), "spk": x.get("spk"), "t": x["text"]} for x in sents]
            except MediaError:
                st["sentences"] = []
            st["has_key"] = bool(SECRETS.get_api_key()[0] or llm_factory)
            proj = app.state.store.load(pid)
            tb = (load_json_t(pid) or {}).get("timebase", "")
            st["preview"] = None
            work = app.state.store.work_dir(pid)
            for c in sorted([m for m in proj.get("media", []) if m["role"] == "camera"],
                            key=lambda m: 0 if (m.get("shot") or {}).get("kind") == "wide" else 1):
                if not (work / "proxies" / f"{c['id']}-{c['hash']}.mp4").exists():
                    continue
                sy = proj.get("sync", {}).get(c["id"], {})
                if tb == "mic" and sy.get("ok"):
                    st["preview"] = {"media_id": c["id"], "offset_s": sy["offset_s"], "scale": sy["scale"]}
                    break
                if tb == f"camera:{c['id']}":
                    st["preview"] = {"media_id": c["id"], "offset_s": 0.0, "scale": 1.0}
                    break
            st["defaults"] = CS.DEFAULTS
            st["export_defaults"] = CR.DEFAULTS
            return st
        except ProjectError as e:
            _err(e, 404)

    @app.post("/api/projects/{pid}/clips/find")
    def find_clips(pid: str, body: FindClipsIn):
        try:
            app.state.store.path(pid)
            clean = CS.normalize(body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        factory = _llm_factory()
        return app.state.jobs.submit(pid, "clips-find", lambda ctx: CS.find_clips(ctx, store, pid, clean, factory),
                                     "Recherche des moments forts")

    @app.patch("/api/projects/{pid}/clips/{cid}")
    def patch_clip(pid: str, cid: str, body: ClipPatch):
        try:
            return CS.update_clip(app.state.store, pid, cid, body.model_dump(exclude_none=True))
        except (ProjectError, MediaError) as e:
            _err(e)

    @app.post("/api/projects/{pid}/clips/bulk")
    def bulk_clips(pid: str, body: BulkIn):
        if body.action not in ("approve_above", "reject_below", "reset"):
            _err(ValueError("Action inconnue."))
        try:
            return {"changed": CS.bulk(app.state.store, pid, body.action, body.min_score)}
        except ProjectError as e:
            _err(e)

    @app.post("/api/projects/{pid}/clips/export")
    def export_clips(pid: str, body: ExportClipsIn):
        try:
            app.state.store.path(pid)
            clean = CR.normalize(body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(pid, "clips-export", lambda ctx: CR.run_clips(ctx, store, pid, body.ids, clean),
                                     "Export des clips verticaux")

    @app.get("/api/projects/{pid}/clip-file/{name}")
    def clip_file(pid: str, name: str):
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(mp4|json)", name):
            raise HTTPException(404, "Fichier introuvable.")
        try:
            f = app.state.store.path(pid) / "exports" / "clips" / name
        except ProjectError as e:
            _err(e, 404)
        if not f.exists():
            raise HTTPException(404, "Fichier introuvable : lance l'export.")
        return FileResponse(f, media_type="video/mp4" if f.suffix == ".mp4" else "application/json")

    # ------------------------------------------------------------------ phase 7 : pack de publication
    @app.get("/api/projects/{pid}/publish")
    def get_publish(pid: str):
        try:
            st = PS.get_state(app.state.store, pid)
        except (ProjectError, MediaError) as e:
            _err(e, 404)
        st["has_key"] = SECRETS.get_api_key()[0] is not None
        st["models"] = CSEL.MODELS
        return st

    @app.post("/api/projects/{pid}/publish/texts")
    def publish_texts(pid: str, body: FindClipsIn):
        try:
            app.state.store.path(pid)
            clean = PK.normalize(body.settings)
        except (ProjectError, MediaError) as e:
            _err(e)
        store, factory = app.state.store, _llm_factory()
        return app.state.jobs.submit(pid, "publish-texts", lambda ctx: PS.find_texts(ctx, store, pid, clean, factory),
                                     "Rédaction des textes de publication")

    @app.patch("/api/projects/{pid}/publish/texts")
    def patch_publish_texts(pid: str, body: TextsPatch):
        try:
            return PS.save_texts(app.state.store, pid, body.model_dump(exclude_none=True))
        except (ProjectError, MediaError, ValueError, KeyError) as e:
            _err(e)

    @app.post("/api/projects/{pid}/publish/build")
    def publish_build(pid: str, body: FindClipsIn):
        try:
            app.state.store.path(pid)
            clean = PK.normalize(body.settings)
            PK.resolve_sources(app.state.store, pid, clean)
        except (ProjectError, MediaError) as e:
            _err(e)
        store = app.state.store
        return app.state.jobs.submit(pid, "publish-build", lambda ctx: PK.build_pack(ctx, store, pid, clean),
                                     "Préparation du dossier de publication")

    @app.get("/api/projects/{pid}/publish-file/{slug}/{name}")
    def publish_file(pid: str, slug: str, name: str):
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+", slug) or not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(txt|md|json|srt|jpg|mp3|mp4)", name):
            raise HTTPException(404, "Fichier introuvable.")
        try:
            f = app.state.store.path(pid) / "exports" / "publication" / slug / name
        except ProjectError as e:
            _err(e, 404)
        if not f.is_file():
            raise HTTPException(404, "Fichier introuvable : prépare le dossier.")
        return FileResponse(f)

    @app.post("/api/projects/{pid}/publish/reveal")
    def publish_reveal(pid: str):
        try:
            res = (app.state.store.load(pid).get("publication") or {}).get("result")
            if not res:
                raise MediaError("Le dossier n'est pas encore prêt.")
        except (ProjectError, MediaError) as e:
            _err(e)
        if sys.platform == "darwin":
            subprocess.Popen(["open", res["dir"]])
        return {"path": res["dir"]}

    @app.get("/publish")
    def publish_page():
        return FileResponse(WEB / "publish.html")

    # ------------------------------------------------------------------ « Faire l'épisode » (mode simple)
    @app.get("/api/projects/{pid}/auto")
    def get_auto(pid: str):
        try:
            proj = app.state.store.load(pid)
        except ProjectError as e:
            _err(e, 404)
        a = proj.get("auto") or {}
        clips = proj.get("clips") or {}
        return {"plan": AUTO.plan_of(proj), "labels": AUTO.LABELS, "steps": a.get("steps") or {}, "ended": a.get("ended"),
                "has_key": SECRETS.get_api_key()[0] is not None,
                "clips": {"count": len(clips.get("items") or []), "approved": sum(1 for c in clips.get("items") or [] if c.get("status") == "approved")},
                "has_texts": bool((proj.get("publication") or {}).get("texts")), "has_pack": bool((proj.get("publication") or {}).get("result")),
                "name": proj.get("name", "")}

    @app.post("/api/projects/{pid}/auto")
    def run_auto(pid: str, body: AutoIn):
        try:
            proj = app.state.store.load(pid)
            if not AUTO.plan_of(proj)["ready"]:
                raise MediaError("Importe d'abord les fichiers de l'épisode (menu Outils → Importer & transcrire).")
            tr = _transcriber()
        except (ProjectError, MediaError) as e:
            _err(e)
        store, factory = app.state.store, _llm_factory()
        return app.state.jobs.submit(pid, "auto", lambda ctx: AUTO.run_episode(ctx, store, pid, tr, factory, body.options),
                                     "Faire l'épisode")

    @app.get("/episode")
    def episode_page():
        return FileResponse(WEB / "episode.html")

    @app.get("/brand-logo")
    def brand_logo():
        lg = BR.load_brand().get("logo")
        if not lg or not Path(lg).is_file():
            from fastapi import Response
            return Response(status_code=204)             # pas de logo : l'en-tête n'affiche que le nom
        return FileResponse(lg)

    # ------------------------------------------------------------------ archiver sur un Drive et libérer la place
    @app.get("/api/projects/{pid}/archive")
    def get_archive(pid: str):
        try:
            return ARC.inspect(app.state.store, pid)
        except (ProjectError, MediaError) as e:
            _err(e, 404)

    @app.post("/api/projects/{pid}/archive")
    def run_archive(pid: str, body: ArchiveIn):
        try:
            app.state.store.path(pid)
        except ProjectError as e:
            _err(e, 404)
        store = app.state.store
        cfg = load_config()
        cfg["archive_dest"] = body.dest
        save_config(cfg)
        return app.state.jobs.submit(pid, "archive", lambda ctx: ARC.archive_project(
            ctx, store, pid, body.dest, body.delete_local, body.include_imported, body.delete_imported), "Archivage de l'épisode")

    @app.post("/api/projects/{pid}/archive/restore")
    def run_restore(pid: str):
        try:
            app.state.store.path(pid)
        except ProjectError as e:
            _err(e, 404)
        store = app.state.store
        return app.state.jobs.submit(pid, "archive-restore", lambda ctx: ARC.restore_project(ctx, store, pid), "Restauration de l'épisode")

    @app.get("/api/archive/last")
    def archive_last():
        return {"dest": load_config().get("archive_dest", "")}

    @app.post("/api/pick-folder")
    def pick_folder():
        if sys.platform != "darwin":
            raise HTTPException(501, "Sélecteur disponible sur Mac seulement : colle un chemin à la place.")
        p = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Choisis le dossier de destination")'],
                           capture_output=True, text=True)
        return {"path": p.stdout.strip().rstrip("/") if p.returncode == 0 else ""}

    @app.get("/archive")
    def archive_page():
        return FileResponse(WEB / "archive.html")

    @app.get("/clips")
    def clips_page():
        return FileResponse(WEB / "clips.html")

    @app.get("/multicam")
    def multicam_page():
        return FileResponse(WEB / "multicam.html")

    @app.get("/rush")
    def rush_page():
        return FileResponse(WEB / "rush.html")

    @app.get("/audio")
    def audio_page():
        return FileResponse(WEB / "audio.html")

    @app.get("/studio")
    def studio():
        return FileResponse(WEB / "studio.html")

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
