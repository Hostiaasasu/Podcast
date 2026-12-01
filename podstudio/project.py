"""Un projet = un dossier par épisode, avec un fichier project.json."""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from .audio.wav import repair_wav
from .util import atomic_write_json, now_iso, slugify

import json


class ProjectError(Exception):
    pass


class ProjectStore:
    def __init__(self, workdir: Path):
        self.workdir = Path(workdir).expanduser()
        self._lock = threading.RLock()

    def ensure_workdir(self) -> None:
        try:
            self.workdir.mkdir(parents=True, exist_ok=True)
            test = self.workdir / ".ecriture-ok"
            test.write_text("ok")
            test.unlink()
        except OSError as e:
            raise ProjectError(
                f"Impossible d'écrire dans le dossier de travail « {self.workdir} » ({e.strerror or e}). "
                "Choisis un autre dossier dans les réglages."
            )

    def path(self, pid: str) -> Path:
        if not pid or "/" in pid or "\\" in pid or pid.startswith("."):
            raise ProjectError("Identifiant de projet invalide.")
        p = self.workdir / pid
        if not (p / "project.json").exists():
            raise ProjectError("Projet introuvable.")
        return p

    def create(self, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            raise ProjectError("Donne un nom à l'épisode.")
        self.ensure_workdir()
        base = f"{datetime.now():%Y-%m-%d}_{slugify(name)}"
        pid, n = base, 2
        while (self.workdir / pid).exists():
            pid = f"{base}-{n}"
            n += 1
        data = {"version": 1, "id": pid, "name": name, "created_at": now_iso(), "takes": []}
        with self._lock:
            atomic_write_json(self.workdir / pid / "project.json", data)
        return data

    def load(self, pid: str) -> dict:
        with self._lock:
            return json.loads((self.path(pid) / "project.json").read_text(encoding="utf-8"))

    def save(self, pid: str, data: dict) -> None:
        with self._lock:
            atomic_write_json(self.path(pid) / "project.json", data)

    def mutate(self, pid: str, fn) -> dict:
        """Modifie project.json de façon atomique : fn(data) puis sauvegarde."""
        with self._lock:
            data = self.load(pid)
            fn(data)
            self.save(pid, data)
            return data

    def work_dir(self, pid: str) -> Path:
        d = self.path(pid) / "work"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def list(self) -> list[dict]:
        out = []
        if not self.workdir.exists():
            return out
        for d in sorted(self.workdir.iterdir(), reverse=True):
            f = d / "project.json"
            if d.is_dir() and f.exists():
                try:
                    p = json.loads(f.read_text(encoding="utf-8"))
                    out.append({"id": p["id"], "name": p["name"], "created_at": p.get("created_at"),
                                "takes": len(p.get("takes", []))})
                except (OSError, ValueError, KeyError):
                    continue
        return out

    def next_take(self, pid: str) -> tuple[str, Path]:
        data = self.load(pid)
        if (data.get("archive") or {}).get("state") == "archived":
            raise ProjectError("Cet épisode est archivé sur ton Drive : restaure-le avant d'enregistrer dedans (menu Outils → Archiver).")
        n = len(data["takes"]) + 1
        take_id = f"take-{n:03d}"
        d = self.path(pid) / "recordings" / take_id
        d.mkdir(parents=True, exist_ok=True)
        return take_id, d

    def add_take(self, pid: str, take: dict) -> None:
        with self._lock:
            data = self.load(pid)
            data["takes"].append(take)
            self.save(pid, data)

    def update_take(self, pid: str, take_id: str, **fields) -> None:
        with self._lock:
            data = self.load(pid)
            for t in data["takes"]:
                if t["id"] == take_id:
                    t.update(fields)
            self.save(pid, data)

    def recover_interrupted(self) -> list[dict]:
        """Au démarrage : répare les prises restées « en cours » après un plantage."""
        recovered = []
        if not self.workdir.exists():
            return recovered
        for item in self.list():
            pid = item["id"]
            data = self.load(pid)
            changed = False
            for t in data["takes"]:
                if t.get("status") != "recording":
                    continue
                longest = 0
                for ch in t.get("channels", []):
                    for key in ("file", "safety_file"):
                        rel = ch.get(key)
                        if rel and (self.path(pid) / rel).exists():
                            try:
                                longest = max(longest, repair_wav(self.path(pid) / rel))
                            except ValueError:
                                pass
                t["status"] = "recovered"
                t["duration_s"] = round(longest / t.get("samplerate", 48000), 2)
                t["ended_at"] = now_iso()
                changed = True
                recovered.append({"project": pid, "take": t["id"], "duration_s": t["duration_s"]})
            if changed:
                self.save(pid, data)
        return recovered
