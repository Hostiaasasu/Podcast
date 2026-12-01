"""Archiver un épisode terminé sur un Drive (ou un disque) puis libérer la place sur le Mac.

Sécurité : on copie, on VÉRIFIE chaque fichier (taille + empreinte SHA-256 relue sur la copie), et seulement ensuite on supprime
en local. Au moindre doute (copie incomplète, annulation, erreur), rien n'est supprimé. Les fichiers importés qui ne sont pas
dans le dossier de l'épisode (vidéos, micros d'origine) ne sont supprimés que sur demande explicite.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
from pathlib import Path

from .media import MediaError
from .project import ProjectStore
from .util import atomic_write_json, now_iso

CHUNK = 8 * 1024 * 1024
SKIP_DIRS = {"proxies"}                         # recalculables : inutile de les envoyer sur le Drive
KEEP_LOCAL = {"project.json", "transcript", "jobs", "ARCHIVE.txt"}


def is_archived(proj: dict) -> bool:
    return (proj.get("archive") or {}).get("state") == "archived"


def detect_destinations() -> list[dict]:
    home = Path.home()
    out, seen = [], set()
    pats = [str(home / "Library/CloudStorage/GoogleDrive-*/*"), str(home / "Google Drive*"), str(home / "Library/CloudStorage/*Drive*/*"),
            "/Volumes/*"]
    for pat in pats:
        for p in sorted(glob.glob(pat)):
            pp = Path(p)
            if pp.is_dir() and not pp.name.startswith(".") and str(pp) not in seen and pp.name not in ("Macintosh HD",):
                seen.add(str(pp))
                kind = "Google Drive" if "Drive" in str(pp) else "Disque externe"
                out.append({"label": f"{kind} · {pp.name}", "path": str(pp)})
    return out


def _walk(root: Path):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if not (d in SKIP_DIRS and Path(dp).name == "work")]
        for f in fn:
            if f.endswith(".part") or f == ".DS_Store":
                continue
            p = Path(dp) / f
            if p.is_file() and not p.is_symlink():
                yield p


def _imported(proj: dict, root: Path) -> list[dict]:
    """Fichiers importés qui vivent HORS du dossier de l'épisode (vidéos, micros d'origine)."""
    out, seen = [], set()
    for m in proj.get("media", []):
        p = Path(m["path"])
        try:
            inside = root.resolve() in p.resolve().parents
        except OSError:
            inside = False
        if p.is_file() and not inside and str(p) not in seen:
            seen.add(str(p))
            out.append({"id": m["id"], "name": m["name"], "path": str(p), "size": p.stat().st_size, "role": m["role"]})
    return out


def inspect(store: ProjectStore, pid: str) -> dict:
    root = store.path(pid)
    proj = store.load(pid)
    sizes = {"project": 0, "recordings": 0, "exports": 0, "work": 0}
    for p in _walk(root):
        s = p.stat().st_size
        top = p.relative_to(root).parts[0]
        sizes["project"] += s
        if top in sizes:
            sizes[top] += s
    imp = _imported(proj, root)
    return {"archived": is_archived(proj), "archive": proj.get("archive"), "sizes": sizes, "imported": imp,
            "imported_bytes": sum(i["size"] for i in imp), "destinations": detect_destinations(), "name": proj.get("name", "")}


def _copy_hash(src: Path, dst: Path, ctx, label: str, base: float, span: float) -> tuple[str, int]:
    """Copie par blocs en calculant l'empreinte de la source ; écrit en .part puis renomme."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    h, n, total = hashlib.sha256(), 0, max(1, src.stat().st_size)
    try:
        with open(src, "rb") as fi, open(part, "wb") as fo:
            while True:
                ctx.check()
                b = fi.read(CHUNK)
                if not b:
                    break
                h.update(b)
                fo.write(b)
                n += len(b)
                ctx.progress(base + span * n / total, f"Copie : {label}")
            fo.flush()
            os.fsync(fo.fileno())
        part.replace(dst)
    finally:
        part.unlink(missing_ok=True)
    return h.hexdigest(), n


def _hash(path: Path, ctx=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if ctx:
                ctx.check()
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def archive_project(ctx, store: ProjectStore, pid: str, dest_dir: str, delete_local: bool = True, include_imported: bool = True,
                    delete_imported: bool = False) -> dict:
    root = store.path(pid)
    proj = store.load(pid)
    if is_archived(proj):
        raise MediaError("Cet épisode est déjà archivé.")
    if not dest_dir:
        raise MediaError("Choisis où archiver (ton Google Drive, un disque…).")
    base = Path(dest_dir).expanduser()
    if not base.is_dir():
        raise MediaError("Le dossier de destination est introuvable. Le Drive est-il bien ouvert ? Le disque est-il branché ?")
    if not os.access(base, os.W_OK):
        raise MediaError("Impossible d'écrire dans ce dossier de destination (droits insuffisants).")
    dest = base / pid
    try:
        if root.resolve() == dest.resolve() or root.resolve() in dest.resolve().parents:
            raise MediaError("La destination ne peut pas être dans le dossier de l'épisode.")
    except OSError:
        pass
    if dest.exists() and any(dest.iterdir()):
        raise MediaError(f"Le dossier « {pid} » existe déjà à cet endroit. Choisis une autre destination ou supprime-le d'abord.")
    files = [(p, "project/" + p.relative_to(root).as_posix()) for p in _walk(root)]
    imp = _imported(proj, root) if include_imported else []
    total = sum(p.stat().st_size for p, _ in files) + sum(i["size"] for i in imp)
    free = shutil.disk_usage(base).free
    if total > free - 1_000_000_000:
        raise MediaError(f"Pas assez de place à destination : il faut {total / 1e9:.1f} Go, il en reste {free / 1e9:.1f} Go.")
    ctx.progress(0.0, "Préparation de la copie…")
    manifest: list[dict] = []
    done, grand = 0, max(1, total)
    jobs = [(p, rel, "project") for p, rel in files] + [(Path(i["path"]), f"_media/{k:02d}-{i['name']}", "imported") for k, i in enumerate(imp)]
    created = False
    try:
        for src, rel, kind in jobs:
            size = src.stat().st_size
            dst = dest / rel
            sha, n = _copy_hash(src, dst, ctx, src.name, 0.0 + 0.6 * done / grand, 0.6 * size / grand)
            manifest.append({"rel": rel, "src": str(src), "size": n, "sha256": sha, "kind": kind})
            created = True
            done += size
        # vérification : on RELIT chaque copie et on compare à l'empreinte de la source
        ctx.progress(0.6, "Vérification des copies…")
        vdone = 0
        for e in manifest:
            ctx.check()
            d = dest / e["rel"]
            if not d.is_file() or d.stat().st_size != e["size"] or _hash(d, ctx) != e["sha256"]:
                raise MediaError(f"La copie de « {Path(e['rel']).name} » est différente de l'original : rien n'a été supprimé. "
                                 "Relance l'archivage (vérifie la connexion du Drive / du disque).")
            vdone += e["size"]
            ctx.progress(0.6 + 0.3 * vdone / grand, "Vérification des copies…")
        atomic_write_json(dest / "archive.json", {"id": pid, "name": proj.get("name"), "at": now_iso(), "files": manifest})
    except BaseException:
        if created:
            shutil.rmtree(dest, ignore_errors=True)          # on ne laisse pas une archive incomplète
        raise
    freed = 0
    deleted_imported: list[str] = []
    if delete_local:
        ctx.progress(0.92, "Libération de la place sur le Mac…")
        for e in manifest:
            if e["kind"] == "project":
                top = Path(e["rel"]).parts[1]
                if top in KEEP_LOCAL or (len(Path(e["rel"]).parts) == 2 and top in KEEP_LOCAL):
                    continue
                p = Path(e["src"])
                if p.exists():
                    p.unlink()
                    freed += e["size"]
            elif delete_imported:
                p = Path(e["src"])
                if p.exists():
                    p.unlink()
                    freed += e["size"]
                    deleted_imported.append(e["src"])
        for sub in ("recordings", "exports", "audio", "work"):          # dossiers vides (et proxies recalculables)
            d = root / sub
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
    info = {"state": "archived" if delete_local else "copied", "dest": str(dest), "at": now_iso(), "files": len(manifest), "bytes": total,
            "freed_bytes": freed, "imported": [{"src": e["src"], "rel": e["rel"], "deleted": e["src"] in deleted_imported}
                                                 for e in manifest if e["kind"] == "imported"]}
    store.mutate(pid, lambda d: d.__setitem__("archive", info))
    if delete_local:
        (root / "ARCHIVE.txt").write_text(f"Épisode archivé le {info['at']}\nDossier : {dest}\nRestaure-le depuis PodStudio (page Archiver).\n", encoding="utf-8")
    ctx.progress(1.0, f"Archivé : {len(manifest)} fichiers vérifiés, {freed / 1e9:.2f} Go libérés sur le Mac")
    return info


def restore_project(ctx, store: ProjectStore, pid: str) -> dict:
    root = store.path(pid)
    proj = store.load(pid)
    arc = proj.get("archive") or {}
    if arc.get("state") != "archived":
        raise MediaError("Cet épisode n'est pas archivé.")
    dest = Path(arc["dest"])
    man = None
    try:
        man = json.loads((dest / "archive.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if not man:
        raise MediaError("L'archive est introuvable. Le Drive est-il ouvert (et synchronisé) ? Le disque est-il branché ?")
    entries = man["files"]
    total = max(1, sum(e["size"] for e in entries))
    done = 0
    remap: dict[str, str] = {}
    for e in entries:
        ctx.check()
        src = dest / e["rel"]
        if not src.is_file():
            raise MediaError(f"Fichier manquant dans l'archive : {Path(e['rel']).name}. Laisse le Drive finir de synchroniser, puis relance.")
        if e["kind"] == "project":
            target = root / Path(e["rel"]).relative_to("project")
        else:
            orig = Path(e["src"])
            target = orig if not orig.exists() and orig.parent.exists() else root / "restored-media" / Path(e["rel"]).name
        keep = e["kind"] == "project" and Path(e["rel"]).parts[1] in KEEP_LOCAL
        if (target.exists() and target.stat().st_size == e["size"]) or (keep and target.exists()):
            done += e["size"]                      # déjà là (et on ne réécrase jamais project.json / la transcription locale)
            continue
        sha, n = _copy_hash(src, target, ctx, src.name, 0.9 * done / total, 0.9 * e["size"] / total)
        if sha != e["sha256"]:
            target.unlink(missing_ok=True)
            raise MediaError(f"La copie restaurée de « {src.name} » est abîmée (empreinte différente). Relance la restauration.")
        done += e["size"]
        if e["kind"] == "imported" and str(target) != e["src"]:
            remap[e["src"]] = str(target)

    def fix(d):
        for m in d.get("media", []):
            if m["path"] in remap:
                m["path"] = remap[m["path"]]
        d["archive"] = dict(d["archive"], state="restored", restored_at=now_iso())
    store.mutate(pid, fix)
    (root / "ARCHIVE.txt").unlink(missing_ok=True)
    ctx.progress(1.0, "Épisode restauré sur le Mac")
    return {"restored": len(entries), "remapped": len(remap)}
