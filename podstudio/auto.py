"""« Faire l'épisode » : enchaîne les étapes automatiques avec les réglages par défaut ; l'humain relit à la fin.

Analyse (synchro + transcription) → audio pro → montage vidéo (multicaméra, sinon rush) → moments forts → textes.
Les étapes non essentielles qui échouent n'arrêtent pas les suivantes : l'échec est noté et expliqué.
"""
from __future__ import annotations

from typing import Callable

from .audio import master as AM
from .clips import service as CS
from .media import MediaError
from .multicam import render as MR
from .pipeline import run_pipeline
from .project import ProjectStore
from .publish import pack as PK, service as PS
from .rush import render as RR
from .util import now_iso

LABELS = {"analyse": "Analyse : synchro et transcription", "audio": "Audio pro", "video": "Montage vidéo",
          "clips": "Moments forts (clips)", "texts": "Textes de publication"}


def plan_of(proj: dict) -> dict:
    media = proj.get("media", [])
    mics = [m for m in media if m["role"] == "mic"]
    cams = [m for m in media if m["role"] == "camera"]
    if not media:
        video = None
    elif len(cams) >= 2 and mics:
        video = "multicam"
    elif cams:
        video = "rush"
    else:
        video = None
    steps = ["analyse"] + (["audio"] if mics else []) + (["video"] if video else []) + ["clips", "texts"]
    return {"mics": len(mics), "cameras": len(cams), "video": video, "steps": steps, "ready": bool(media)}


def _set(store, pid, step, status, msg=""):
    def w(d):
        a = d.setdefault("auto", {"steps": {}})
        a.setdefault("steps", {})[step] = {"status": status, "message": msg, "at": now_iso()}
    store.mutate(pid, w)


class _Sub:
    def __init__(self, ctx, lo, hi):
        self.ctx, self.lo, self.hi, self.cancel = ctx, lo, hi, ctx.cancel

    def progress(self, p, msg=None):
        self.ctx.progress(self.lo + (self.hi - self.lo) * min(1.0, max(0.0, p)), msg)

    def check(self):
        self.ctx.check()


def run_episode(ctx, store: ProjectStore, pid: str, transcriber, llm_factory: Callable | None, options: dict | None) -> dict:
    o = {"video": True, "claude": True, "language": "fr"}
    o.update(options or {})
    proj = store.load(pid)
    pl = plan_of(proj)
    if not pl["ready"]:
        raise MediaError("Importe d'abord les fichiers de l'épisode (menu Outils → Importer & transcrire).")
    steps = [s for s in pl["steps"] if not (s == "video" and not o["video"])]
    store.mutate(pid, lambda d: d.__setitem__("auto", {"steps": {s: {"status": "todo", "message": ""} for s in steps}, "options": o,
                                                        "plan": pl, "started": now_iso()}))
    weights = {"analyse": 0.35, "audio": 0.15, "video": 0.3, "clips": 0.1, "texts": 0.1}
    tot = sum(weights[s] for s in steps)
    acc, outcome = 0.0, {}
    use_ai = bool(o["claude"] and llm_factory is not None)
    for s in steps:
        ctx.check()
        lo, hi = acc / tot, (acc + weights[s]) / tot
        acc += weights[s]
        sub = _Sub(ctx, lo, hi)
        ctx.progress(lo, LABELS[s] + "…")
        _set(store, pid, s, "running")
        try:
            if s == "analyse":
                run_pipeline(sub, store, pid, transcriber, o["language"])
            elif s == "audio":
                AM.run_audio(sub, store, pid, None)
            elif s == "video":
                if pl["video"] == "multicam":
                    MR.run_multicam(sub, store, pid, None)
                else:
                    RR.run_rush(sub, store, pid, None, RR.normalize({}))
            elif s == "clips":
                CS.find_clips(sub, store, pid, {"mode": "claude" if use_ai else "heuristique"}, llm_factory if use_ai else None)
            elif s == "texts":
                cur = (store.load(pid).get("publication") or {}).get("settings") or {}
                PS.find_texts(sub, store, pid, dict(cur, mode="claude" if use_ai else "heuristique"), llm_factory if use_ai else None)
            _set(store, pid, s, "done")
            outcome[s] = "done"
        except MediaError as e:
            if str(e).startswith("Annul") or ctx.cancel.is_set():
                raise
            _set(store, pid, s, "failed", str(e))
            outcome[s] = "failed"
            if s == "analyse":                      # sans transcription, rien d'utile ne peut suivre
                raise
        except Exception as e:  # noqa: BLE001
            if ctx.cancel.is_set():
                raise
            _set(store, pid, s, "failed", f"Erreur inattendue : {e}")
            outcome[s] = "failed"
            if s == "analyse":
                raise
    store.mutate(pid, lambda d: d["auto"].update({"ended": now_iso()}))
    ok = sum(1 for v in outcome.values() if v == "done")
    ctx.progress(1.0, f"Terminé : {ok}/{len(steps)} étapes réussies" + ("" if ok == len(steps) else " — regarde celles en échec"))
    return {"steps": outcome, "ai": use_ai}
