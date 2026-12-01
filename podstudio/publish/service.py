"""Orchestration : textes (Claude ou sans IA), édition, état de la page « Publier »."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from ..clips import select as SEL
from ..clips.sentences import build_sentences
from ..media import MediaError
from ..project import ProjectStore
from ..util import now_iso
from . import pack as PK
from . import texts as TX


def _words(store: ProjectStore, pid: str) -> list[dict]:
    from ..clips.service import transcript_words
    return transcript_words(store, pid)


def find_texts(ctx, store: ProjectStore, pid: str, settings: dict | None,
               selector_factory: Callable[[str], SEL.ClaudeSelector] | None = None) -> dict:
    s = PK.normalize(settings)
    words = _words(store, pid)
    sents = build_sentences(words)
    dur = words[-1]["end"]
    if len(sents) < 4 or dur < 20:
        raise MediaError("La transcription est trop courte pour préparer une publication (moins de 20 secondes).")
    proj = store.load(pid)
    name = proj.get("name", "")
    usage: dict = {}
    if s["mode"] == "claude":
        if selector_factory is None:
            raise MediaError("Aucune clé API Claude : renseigne-la sur la page « Clips », ou choisis le mode « sans IA ».")
        ctx.progress(0.1, "Claude rédige les titres, la description et les chapitres…")
        res = TX.generate(selector_factory(s["model"]), sents, dur, s["language"], s["context"] or f"Épisode « {name} »")
        usage = res["usage"]
        t = TX.finalize(res["raw"], sents, dur, name, "claude")
    else:
        ctx.progress(0.3, "Analyse locale (sans IA)…")
        t = TX.heuristic(sents, dur, name)
    t["at"] = now_iso()
    t["usage"] = usage
    store.mutate(pid, lambda d: d.setdefault("publication", {}).update({"texts": t, "settings": s}))
    ctx.progress(1.0, "Textes prêts à relire")
    return {"engine": t["engine"], "usage": usage}


def save_texts(store: ProjectStore, pid: str, patch: dict) -> dict:
    out: dict = {}

    def work(d):
        pub = d.get("publication") or {}
        t = pub.get("texts")
        if not t:
            raise MediaError("Pas encore de textes : génère-les d'abord.")
        if "titles" in patch:
            ti = [str(x).strip()[:TX.YT_TITLE_MAX] for x in patch["titles"]][:3]
            if not ti or not all(ti):
                raise MediaError("Un titre ne peut pas être vide.")
            t["titles"] = ti
        if "title_idx" in patch:
            t["title_idx"] = max(0, min(int(patch["title_idx"]), len(t["titles"]) - 1))
        if "description" in patch:
            t["description"] = str(patch["description"]).strip()[:3500]
        if "show_notes" in patch:
            t["show_notes"] = [str(x).strip()[:300] for x in patch["show_notes"] if str(x).strip()][:12]
        if "hashtags" in patch:
            t["hashtags"] = TX.clean_hashtags(patch["hashtags"], 15)
        if "quote" in patch:
            t["quote"] = dict(t.get("quote") or {}, text=str(patch["quote"]).strip()[:300])
        if "chapters" in patch:
            ch = sorted(({"t": max(0.0, float(c["t"])), "title": str(c["title"]).strip()[:60] or "Suite", "sent": c.get("sent", 0)}
                         for c in patch["chapters"]), key=lambda c: c["t"])
            res: list[dict] = []
            for c in ch:
                if not res or c["t"] - res[-1]["t"] >= 10:
                    res.append(c)
            if res:
                res[0]["t"] = 0.0
            t["chapters"] = res
        t["edited"] = True
        out.update(t)
    store.mutate(pid, work)
    return out


def get_state(store: ProjectStore, pid: str) -> dict:
    proj = store.load(pid)
    pub = proj.get("publication") or {}
    vids = PK.exports_videos(store, pid)
    final = (proj.get("audio") or {}).get("result", {}).get("file")
    return {"settings": pub.get("settings") or PK.normalize({"show": proj.get("name", "")}), "texts": pub.get("texts"),
            "result": pub.get("result"), "videos": vids, "has_final_audio": bool(final and Path(final).is_file()),
            "has_rush_edl": bool((proj.get("rush") or {}).get("edl")), "clips_exported": len((proj.get("clips") or {}).get("exports") or []),
            "has_transcript": (store.path(pid) / "transcript" / "transcript.json").exists(), "defaults": PK.DEFAULTS}
