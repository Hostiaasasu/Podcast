"""Orchestration : trouver les moments forts, puis valider / rejeter / ajuster avant l'export."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Callable

import numpy as np

from ..media import MediaError
from ..pipeline import _env
from ..project import ProjectStore
from ..transcript import load_json
from ..util import atomic_write_json, now_iso
from . import select as SEL
from .sentences import bounds_from_sentences, build_sentences

DEFAULTS = {"mode": "claude", "model": SEL.DEFAULT_MODEL, "count": 14, "min_s": 20.0, "max_s": 60.0,
            "language": "français", "context": ""}


def normalize(raw: dict | None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in s})
    if s["mode"] not in ("claude", "heuristique"):
        s["mode"] = "claude"
    if s["model"] not in SEL.MODELS:
        s["model"] = SEL.DEFAULT_MODEL
    s["count"] = int(min(20, max(3, int(s["count"]))))
    s["min_s"] = float(min(55, max(10, s["min_s"])))
    s["max_s"] = float(min(90, max(s["min_s"] + 5, s["max_s"])))
    s["context"] = str(s["context"])[:600]
    return s


def transcript_words(store: ProjectStore, pid: str) -> list[dict]:
    t = load_json(store.path(pid) / "transcript" / "transcript.json")
    if t is None or not t.get("words"):
        raise MediaError("Pas encore de transcription : lance l'analyse (page « Importer & transcrire »).")
    return t["words"]


def sentences_of(store: ProjectStore, pid: str) -> tuple[list[dict], list[dict]]:
    words = transcript_words(store, pid)
    return build_sentences(words), words


def find_clips(ctx, store: ProjectStore, pid: str, settings: dict | None,
               selector_factory: Callable[[str], SEL.ClaudeSelector] | None = None) -> dict:
    s = normalize(settings)
    sents, words = sentences_of(store, pid)
    if len(sents) < 3 or words[-1]["end"] - words[0]["start"] < s["min_s"] * 1.2:
        raise MediaError("La transcription est trop courte pour y chercher des clips.")
    usage = {}
    engine = s["mode"]
    ctx.progress(0.05, "Lecture de la transcription…")
    if s["mode"] == "claude":
        if selector_factory is None:
            raise MediaError("Aucune clé API Claude : renseigne-la dans « Réglages Claude », ou choisis le mode « sans IA ».")
        sel = selector_factory(s["model"])
        proj = store.load(pid)
        ctx.progress(0.1, f"Claude analyse {len(sents)} phrases ({SEL.estimate_tokens(SEL.format_transcript(sents)) // 1000} k tokens)…")
        res = sel.select(sents, s["count"], s["min_s"], s["max_s"], s["language"],
                         s["context"] or f"Épisode « {proj.get('name', '')} »")
        usage = dict(res["usage"], model=res["model"])
        items = SEL.finalize(res["raw"], sents, words, s["count"], s["min_s"], s["max_s"], engine="claude")
        if not items:
            raise MediaError("Claude n'a proposé aucun extrait exploitable. Réessaie, ou augmente la durée maximale.")
    else:
        ctx.progress(0.2, "Analyse locale (sans IA)…")
        mics = [m for m in store.load(pid).get("media", []) if m["role"] == "mic"]
        energy = None
        if mics:
            try:
                work = store.work_dir(pid)
                energy = np.max([_env(work, "mic:" + m["hash"], [m["path"]], m["duration"], ctx) for m in mics[:2]], axis=0)
            except Exception:  # noqa: BLE001
                energy = None
        items = SEL.heuristic_candidates(sents, words, s["count"], s["min_s"], s["max_s"], energy)
        if not items:
            raise MediaError("Aucun extrait trouvé automatiquement. Essaie le mode Claude ou une durée plus large.")
    data = {"items": items, "settings": s, "usage": usage, "engine": engine, "at": now_iso()}
    store.mutate(pid, lambda d: d.__setitem__("clips", data))
    ctx.progress(1.0, f"{len(items)} moments forts trouvés")
    return {"count": len(items), "usage": usage}


def get_state(store: ProjectStore, pid: str) -> dict:
    proj = store.load(pid)
    cl = proj.get("clips") or {}
    return {"items": cl.get("items", []), "settings": cl.get("settings") or normalize({}), "usage": cl.get("usage") or {},
            "engine": cl.get("engine"), "exports": cl.get("exports") or [], "at": cl.get("at")}


def update_clip(store: ProjectStore, pid: str, cid: str, patch: dict) -> dict:
    """Valider / rejeter / renommer / déplacer les bornes (en numéros de phrases). Les bornes restent sur des phrases."""
    sents, words = sentences_of(store, pid)
    out: dict = {}

    def work(d):
        cl = d.get("clips") or {}
        c = next((x for x in cl.get("items", []) if x["id"] == cid), None)
        if c is None:
            raise MediaError("Clip introuvable.")
        if "status" in patch:
            if patch["status"] not in ("pending", "approved", "rejected"):
                raise MediaError("Statut inconnu.")
            c["status"] = patch["status"]
        if "title" in patch:
            c["title"] = str(patch["title"]).strip()[:80] or c["title"]
        if "keywords" in patch:
            c["keywords"] = [str(k).strip() for k in patch["keywords"] if str(k).strip()][:3]
        if "sa" in patch or "sb" in patch:
            sa, sb = int(patch.get("sa", c["sa"])), int(patch.get("sb", c["sb"]))
            if not (0 <= sa < len(sents) and 0 <= sb < len(sents)) or sb < sa:
                raise MediaError("Bornes invalides (début après la fin, ou hors de l'épisode).")
            c["sa"], c["sb"] = sa, sb
            c["a"], c["b"] = bounds_from_sentences(sents, words, sa, sb)
            c["dur"] = round(c["b"] - c["a"], 1)
            c["speaker"] = sents[sa].get("spk")
            c["edited"] = True
        lo, hi = (cl.get("settings") or {}).get("min_s", 20), (cl.get("settings") or {}).get("max_s", 60)
        c["warn"] = ("Trop court" if c["dur"] < lo - 2 else "Trop long" if c["dur"] > hi + 5 else None)
        out.update(c)
    store.mutate(pid, work)
    return out


def bulk(store: ProjectStore, pid: str, action: str, min_score: int = 0) -> int:
    n = 0

    def work(d):
        nonlocal n
        for c in (d.get("clips") or {}).get("items", []):
            if action == "approve_above" and c["score"] >= min_score and c["status"] != "rejected":
                c["status"] = "approved"; n += 1
            elif action == "reject_below" and c["score"] < min_score and c["status"] != "approved":
                c["status"] = "rejected"; n += 1
            elif action == "reset":
                c["status"] = "pending"; n += 1
    store.mutate(pid, work)
    return n
