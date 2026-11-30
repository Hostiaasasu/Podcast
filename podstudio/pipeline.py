"""Analyse d'un épisode : proxies -> synchro -> transcription -> locuteurs -> glossaire.

Chaque étape est mise en cache : relancer après un arrêt ou un plantage reprend où on s'était arrêté.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from . import media as M
from .config import home_dir
from .project import ProjectStore
from .sync import estimate_sync
from .transcribe.run import attribute_speakers, transcribe_chunks
from .transcript import (apply_glossary, load_json, prompt_from_glossary, save_transcript)
from .util import now_iso

WEIGHTS = {"proxies": 0.20, "sync": 0.20, "mix": 0.05, "asr": 0.50, "post": 0.05}


def glossary_path() -> Path:
    return home_dir() / "glossary.json"


def load_glossary() -> dict:
    return load_json(glossary_path(), {"terms": []})


class _Prog:
    """Progression globale pondérée à partir de progressions d'étapes."""
    def __init__(self, ctx, steps: list[str]):
        tot = sum(WEIGHTS[s] for s in steps)
        self.ctx, self.w, self.base, self.cur = ctx, {s: WEIGHTS[s] / tot for s in steps}, 0.0, None

    def step(self, name: str):
        self.cur = name
        return self

    def __call__(self, frac: float, msg: str | None = None):
        self.ctx.progress(self.base + self.w[self.cur] * frac, msg)

    def done(self):
        self.base += self.w[self.cur]


def _env(work: Path, key: str, paths: list[str], duration: float, ctx, prog=None) -> np.ndarray:
    f = work / "env" / f"{hashlib.sha1((key + ':v2').encode()).hexdigest()[:16]}.npy"
    if f.exists():
        return np.load(f)
    e = M.envelope(paths, cancel=ctx.cancel, on_progress=prog, duration=duration)
    f.parent.mkdir(parents=True, exist_ok=True)
    np.save(f, e)
    return e


def run_pipeline(ctx, store: ProjectStore, pid: str, transcriber, language: str = "fr",
                 force: bool = False, do_proxies: bool = True) -> dict:
    proj = store.load(pid)
    media = proj.get("media", [])
    mics = [m for m in media if m["role"] == "mic"]
    cams = [m for m in media if m["role"] == "camera"]
    if not media:
        raise M.MediaError("Importe d'abord des fichiers (vidéos et/ou audio) dans cet épisode.")
    for m in media:
        if not Path(m["path"]).exists():
            raise M.MediaError(f"Le fichier « {m['name']} » est introuvable (disque externe débranché ?).")
    work = store.work_dir(pid)
    steps = (["proxies"] if cams and do_proxies else []) + (["sync"] if cams and mics else []) \
        + ["mix", "asr", "post"]
    prog = _Prog(ctx, steps)
    summary: dict = {"steps": steps}

    # 1. proxies
    if "proxies" in steps:
        prog.step("proxies")
        for i, c in enumerate(cams):
            ctx.check()
            dst = work / "proxies" / f"{c['id']}-{c['hash']}.mp4"
            if not dst.exists():
                info = M.probe(c["path"])
                M.make_proxy(c["path"], dst, info,
                             lambda f, i=i: prog((i + f) / len(cams), f"Proxy de « {c['label']} »…"), ctx.cancel)
            prog((i + 1) / len(cams), f"Proxy de « {c['label']} » prêt")
        prog.done()

    # 2. synchro
    ref_paths = [m["path"] for m in mics]
    ref_key = "|".join(m["hash"] for m in mics)
    if "sync" in steps:
        prog.step("sync")
        dur_ref = max(m["duration"] for m in mics)
        prog(0.0, "Analyse du son des micros…")
        e_ref = _env(work, "ref:" + ref_key, ref_paths, dur_ref, ctx)
        syncs = dict(proj.get("sync", {}))
        for i, c in enumerate(cams):
            ctx.check()
            key = ref_key + "/" + c["hash"]
            old = syncs.get(c["id"])
            if old and old.get("key") == key and old.get("ok") and not force:
                prog((i + 1) / len(cams), f"« {c['label']} » déjà synchronisée")
                continue
            if not c["has_audio"]:
                syncs[c["id"]] = {"key": key, "ok": False, "message": "Cette caméra n'a pas de son : synchro impossible."}
                continue
            prog(i / len(cams), f"Synchronisation de « {c['label']} »…")
            e_cam = _env(work, "cam:" + c["hash"], [c["path"]], c["duration"], ctx)
            res = estimate_sync(c["path"], ref_paths, e_cam, e_ref, dur_ref, ctx.cancel).to_dict()
            res.update(key=key, at=now_iso())
            syncs[c["id"]] = res
            store.mutate(pid, lambda d, s=dict(syncs): d.__setitem__("sync", s))
            prog((i + 1) / len(cams))
        prog.done()
        summary["sync"] = syncs

    # 3. source audio de la transcription : micros, sinon son de la 1re caméra
    prog.step("mix")
    if mics:
        src, src_key, timebase = ref_paths, ref_key, "mic"
        total_s = max(m["duration"] for m in mics)
    else:
        c = next((c for c in cams if c["has_audio"]), None)
        if c is None:
            raise M.MediaError("Aucun son à transcrire.")
        src, src_key, timebase, total_s = [c["path"]], c["hash"], f"camera:{c['id']}", c["duration"]
    gloss = load_glossary()
    prompt = prompt_from_glossary(gloss)
    pcm = work / "mix16k.s16le"
    sig_f = work / "mix16k.sig"
    if force or not pcm.exists() or not sig_f.exists() or sig_f.read_text() != src_key:
        pcm.unlink(missing_ok=True)
        M.run_ffmpeg(M._mix_args(src) + ["-vn", "-ar", "16000", "-ac", "1", "-f", "s16le", str(pcm)],
                     total_s, lambda f: prog(f, "Préparation de l'audio…"), ctx.cancel)
        sig_f.write_text(src_key)
    prog.done()

    # 4. transcription (par morceaux, reprenable)
    prog.step("asr")
    signature = hashlib.sha1(f"{src_key}|{transcriber.name}|{language}|{prompt}".encode()).hexdigest()
    words = transcribe_chunks(pcm, total_s, work, transcriber, language, prompt, signature,
                              lambda f, m: prog(f, m), ctx.check)
    prog.done()

    # 5. locuteurs, filtre du silence, glossaire
    prog.step("post")
    prog(0.0, "Attribution des locuteurs…")
    envs: dict[str, np.ndarray] = {}
    for m in (mics if mics else []):
        envs[m["label"]] = _env(work, "mic:" + m["hash"], [m["path"]], m["duration"], ctx)
    info: dict = {}
    if envs:
        words, info = attribute_speakers(words, envs)
        if len(envs) == 1:   # un seul micro : pas de distinction possible (diarisation non faite)
            info["note"] = ("Un seul micro : tous les mots sont attribués à lui. S'il y a plusieurs voix, "
                            "corrige le locuteur dans l'éditeur.")
    words, changes = apply_glossary(words, gloss)
    data = {"version": 1, "language": language, "timebase": timebase, "engine": transcriber.name,
            "speakers": list(envs), "words": words, "created_at": now_iso(), "info": info}
    save_transcript(store.path(pid) / "transcript", data, keep_prev=False)
    prog(1.0, "Transcription terminée")
    summary.update(words=len(words), glossary_changes=len(changes), **info)
    store.mutate(pid, lambda d: d.__setitem__("analysis", {"at": now_iso(), "engine": transcriber.name,
                                                          "words": len(words)}))
    return summary
