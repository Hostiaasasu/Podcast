"""Tâches de fond : progression, annulation, reprise après plantage."""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .media import Cancelled, MediaError
from .project import ProjectStore
from .util import atomic_write_json, now_iso

import json


class JobContext:
    def __init__(self, job: dict, manager: "JobManager"):
        self.job, self.m = job, manager
        self.cancel = threading.Event()
        self._last = 0.0

    def progress(self, p: float, msg: str | None = None) -> None:
        self.job["progress"] = round(max(0.0, min(1.0, p)), 4)
        if msg is not None:
            self.job["message"] = msg
        now = time.monotonic()
        if now - self._last > 1.0:
            self._last = now
            self.m._persist(self.job)

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()


class JobManager:
    def __init__(self, store: ProjectStore, parallel: int = 1):
        self.store = store
        self._sem = threading.Semaphore(max(1, parallel))
        self._ctx: dict[str, JobContext] = {}
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- persistance
    def _path(self, job: dict) -> Path:
        return self.store.path(job["project"]) / "jobs" / f"{job['id']}.json"

    def _persist(self, job: dict) -> None:
        try:
            atomic_write_json(self._path(job), job)
        except Exception:  # noqa: BLE001
            pass

    def mark_interrupted(self) -> int:
        """Au démarrage : les tâches « en cours » d'une session plantée deviennent « interrompues »."""
        n = 0
        for p in self.store.list():
            d = self.store.path(p["id"]) / "jobs"
            if not d.exists():
                continue
            for f in d.glob("*.json"):
                try:
                    j = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if j.get("status") in ("running", "queued"):
                    j["status"], j["message"] = "interrupted", "Interrompue (l'appli s'est arrêtée). Relance : le travail déjà fait est conservé."
                    atomic_write_json(f, j)
                    n += 1
        return n

    # ----------------------------------------------------------------- API
    def submit(self, project_id: str, kind: str, fn: Callable[[JobContext], object], label: str = "") -> dict:
        try:
            archived = (self.store.load(project_id).get("archive") or {}).get("state") == "archived"
        except Exception:  # noqa: BLE001 - projet illisible : l'erreur réelle sera remontée par la tâche
            archived = False
        if archived and kind != "archive-restore":
            raise MediaError("Cet épisode est archivé sur ton Drive : restaure-le d'abord (menu Outils → Archiver).")
        job = {"id": uuid.uuid4().hex[:10], "project": project_id, "kind": kind, "label": label or kind,
               "status": "queued", "progress": 0.0, "message": "En attente…", "error": None,
               "created_at": now_iso(), "created_ns": time.time_ns(), "ended_at": None, "result": None}
        ctx = JobContext(job, self)
        with self._lock:
            self._jobs[job["id"]] = job
            self._ctx[job["id"]] = ctx
        self._persist(job)
        threading.Thread(target=self._run, args=(job, ctx, fn), daemon=True, name=f"job-{job['id']}").start()
        return job

    def _run(self, job: dict, ctx: JobContext, fn) -> None:
        with self._sem:
            if ctx.cancel.is_set():
                job["status"] = "cancelled"
            else:
                job["status"], job["message"] = "running", "Démarrage…"
                self._persist(job)
                try:
                    job["result"] = fn(ctx)
                    job["status"], job["progress"], job["message"] = "done", 1.0, "Terminé ✓"
                except Cancelled:
                    job["status"], job["message"] = "cancelled", "Annulée. Tu peux relancer : le travail déjà fait est conservé."
                except MediaError as e:
                    job["status"], job["error"], job["message"] = "failed", str(e), str(e)
                except Exception as e:  # noqa: BLE001
                    job["status"], job["error"] = "failed", f"{type(e).__name__}: {e}"
                    job["message"] = f"Erreur inattendue : {e}"
        job["ended_at"] = now_iso()
        self._persist(job)

    def cancel(self, job_id: str) -> bool:
        ctx = self._ctx.get(job_id)
        if not ctx:
            return False
        ctx.cancel.set()
        return True

    def get(self, job_id: str) -> dict | None:
        return self._jobs.get(job_id)

    def list(self, project_id: str, limit: int = 10) -> list[dict]:
        live = {j["id"]: j for j in self._jobs.values() if j["project"] == project_id}
        d = self.store.path(project_id) / "jobs"
        out = dict(live)
        if d.exists():
            for f in sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
                try:
                    j = json.loads(f.read_text(encoding="utf-8"))
                    out.setdefault(j["id"], j)
                except (OSError, ValueError):
                    pass
        return sorted(out.values(), key=lambda j: (j["created_at"], j.get("created_ns", 0)), reverse=True)[:limit]

    def wait(self, job_id: str, timeout: float = 60) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            j = self._jobs[job_id]
            if j["status"] not in ("queued", "running"):
                return j
            time.sleep(0.05)
        raise TimeoutError(job_id)
