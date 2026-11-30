"""Import de fichiers/dossiers (vidéos + WAV) dans un projet, sans copier les originaux."""
from __future__ import annotations

from pathlib import Path

from .media import MediaError, probe, quick_hash
from .project import ProjectStore
from .util import now_iso

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".mts", ".m2ts", ".avi", ".mxf", ".webm"}
AUDIO_EXT = {".wav", ".aif", ".aiff", ".mp3", ".m4a", ".flac", ".aac", ".ogg"}


def collect(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.is_file())
        else:
            out.append(p)
    return [f for f in out if f.suffix.lower() in VIDEO_EXT | AUDIO_EXT
            and not f.name.startswith(".") and "_secu-6dB" not in f.name]


def _entry(mid: str, path: Path, role: str | None = None, label: str | None = None) -> dict:
    info = probe(path)
    if role is None:
        role = "camera" if info.has_video else ("mic" if path.suffix.lower() in (".wav", ".aif", ".aiff") else "other")
    return {"id": mid, "role": role, "label": label or path.stem, "path": str(path.resolve()), "name": path.name,
            "hash": quick_hash(path), "duration": round(info.duration, 3), "has_video": info.has_video,
            "has_audio": info.has_audio, "width": info.width, "height": info.height, "fps": info.fps,
            "sample_rate": info.sample_rate, "channels": info.channels, "added_at": now_iso()}


def import_paths(store: ProjectStore, pid: str, paths: list[str]) -> dict:
    files = collect(paths)
    added, skipped, errors = [], [], []
    if not files:
        errors.append("Aucun fichier vidéo ou audio trouvé à cet emplacement.")

    def work(d):
        have = {m["path"] for m in d.setdefault("media", [])}
        n_cam = sum(1 for m in d["media"] if m["role"] == "camera")
        for f in files:
            if str(f.resolve()) in have:
                skipped.append(f.name)
                continue
            try:
                mid = f"m{len(d['media']) + 1:02d}"
                e = _entry(mid, f)
                if e["role"] == "camera":
                    n_cam += 1
                    e["label"] = f"Caméra {n_cam}"
                if e["role"] != "camera" and not e["has_audio"]:
                    raise MediaError(f"« {f.name} » ne contient pas de son.")
                d["media"].append(e)
                added.append(e)
            except MediaError as ex:
                errors.append(str(ex))
    store.mutate(pid, work)
    return {"added": added, "skipped": skipped, "errors": errors}


def import_take(store: ProjectStore, pid: str, take_id: str | None = None) -> dict:
    """Ajoute les WAV d'une prise de la phase 1 (un par micro, avec leur nom)."""
    added, skipped = [], []

    def work(d):
        takes = [t for t in d["takes"] if t.get("status") in ("completed", "recovered", "stopped_disk_full")]
        if not takes:
            raise MediaError("Aucune prise enregistrée dans cet épisode.")
        take = next((t for t in takes if t["id"] == take_id), takes[-1]) if take_id else takes[-1]
        have = {m["path"] for m in d.setdefault("media", [])}
        base = store.path(pid)
        for ch in take["channels"]:
            p = (base / ch["file"]).resolve()
            if str(p) in have:
                skipped.append(ch["label"])
                continue
            e = _entry(f"m{len(d['media']) + 1:02d}", p, role="mic", label=ch["label"])
            e["take"] = take["id"]
            e["beeps"] = take.get("markers", {})
            d["media"].append(e)
            added.append(e)
    store.mutate(pid, work)
    return {"added": added, "skipped": skipped, "errors": []}
