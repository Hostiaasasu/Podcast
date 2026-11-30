"""Orchestration : nettoyage -> équilibrage -> mixage (+ musique) -> -16 LUFS / limiteur -> fichier final."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from .. import media as M
from ..media import MediaError, run_ffmpeg
from ..pipeline import _env
from ..project import ProjectStore
from ..transcribe.run import normalise_env
from ..util import atomic_write_json, now_iso
from . import process as P


def _chain_key(s: dict) -> dict:
    return {k: s[k] for k in ("hp_hz", "denoise_db", "deesser", "eq_mud_db", "eq_presence_db",
                              "comp_threshold_db", "comp_ratio", "bleed_db", "gate_noise_db")}


def _music_clips(store: ProjectStore, pid: str, s: dict, voice_len: float, voice_env: np.ndarray, work: Path, ctx):
    """Prépare intro/outro/fond : positions, niveaux, courbes de ducking. None si pas de musique."""
    mu = s["music"]
    media = {m["id"]: m for m in store.load(pid).get("media", [])}
    picked = {k: media.get(mu.get(f"{k}_id")) for k in ("intro", "outro", "bed")}
    if not any(picked.values()):
        return None
    for k, m in picked.items():
        if m and not Path(m["path"]).exists():
            raise MediaError(f"Le fichier de musique « {m['name']} » est introuvable.")
    li = M.probe(picked["intro"]["path"]).duration if picked["intro"] else 0.0
    lo = M.probe(picked["outro"]["path"]).duration if picked["outro"] else 0.0
    dv = max(0.0, li - mu["intro_overlap_s"]) if picked["intro"] else 0.0
    end_voice = dv + voice_len
    to = max(dv, end_voice - mu["outro_overlap_s"]) if picked["outro"] else end_voice
    total = max(end_voice, to + lo, li)
    steps = int(total / P.HOP) + 200
    duck = P.duck_curve(voice_env, int(dv / P.HOP), steps, mu["duck_db"])
    out: dict = {"voice_delay_s": dv, "total_s": total}
    for kind, start, length in (("intro", 0.0, li), ("outro", to, lo), ("bed", 0.0, total)):
        m = picked[kind]
        if not m:
            continue
        lufs = P.file_lufs(m["path"], ctx.cancel)["lufs"]
        if kind == "bed":
            gain = s["target_lufs"] + mu["bed_db"] + mu["duck_db"] - lufs   # niveau sous la voix = bed_db
        else:
            gain = mu["level_lufs"] - lufs
        gf = work / "audio" / f"{kind}.gain.f32"
        gf.parent.mkdir(parents=True, exist_ok=True)
        P.write_gain(duck, gf, start, start + length)
        out[kind] = {"path": m["path"], "start_s": start, "length_s": length, "gain_db": gain, "gain_file": gf}
    return out


def run_audio(ctx, store: ProjectStore, pid: str, settings: dict | None, window: tuple[float, float] | None = None,
              name: str = "final", with_music: bool = True, raw: bool = False, fmt: str = "wav") -> dict:
    """Traite l'épisode (ou un extrait). raw=True : « avant » = micros bruts, juste mixés au même volume."""
    P.check_filters()
    s = P.normalize_settings(settings)
    proj = store.load(pid)
    mics = [m for m in proj.get("media", []) if m["role"] == "mic"]
    if not mics:
        raise MediaError("Aucun micro (WAV) dans cet épisode : importe les micros d'abord (page Importer & transcrire).")
    for m in mics:
        if not Path(m["path"]).exists():
            raise MediaError(f"Le fichier « {m['name']} » est introuvable (disque externe débranché ?).")
    work = store.work_dir(pid)
    adir = work / "audio"
    adir.mkdir(exist_ok=True)
    outdir = store.path(pid) / "audio"
    outdir.mkdir(exist_ok=True)
    full_len = max(m["duration"] for m in mics)
    t0, t1 = window if window else (0.0, full_len)
    t1 = min(t1, full_len)
    length = t1 - t0
    if length < 1:
        raise MediaError("Extrait trop court.")

    ctx.progress(0.0, "Analyse des niveaux…")
    envs = {m["label"]: _env(work, "mic:" + m["hash"], [m["path"]], m["duration"], ctx) for m in mics}
    gains, speak = (P.bleed_gains(envs, s["bleed_db"], s["gate_noise_db"])
                    if not raw and (s["bleed_db"] > 0 or s["gate_noise_db"] > 0) else ({}, {}))
    n = len(mics)
    tracks, report_tracks = [], []
    # ---- 1. nettoyage de chaque piste (en cache)
    for i, m in enumerate(mics):
        ctx.check()
        base = (i / n) * 0.6
        if raw:
            key = hashlib.sha1(json.dumps([m["hash"], window, "raw"]).encode()).hexdigest()[:12]
            dst = adir / f"raw-{key}.flac"
            if not dst.exists():
                run_ffmpeg(["-ss", f"{t0:.3f}", "-t", f"{length:.3f}", "-i", m["path"], "-ac", "1", "-ar", str(P.SR),
                            "-c:a", "flac", "-sample_fmt", "s32", "-f", "flac", str(dst)], length, None, ctx.cancel)
        else:
            key = hashlib.sha1(json.dumps([m["hash"], window, _chain_key(s)],
                                          sort_keys=True).encode()).hexdigest()[:12]
            dst = adir / f"trk-{key}.flac"
            if not dst.exists():
                ctx.progress(base, f"Nettoyage de « {m['label']} »…")
                P.render_track(m["path"], dst, s, envs[m["label"]], gains.get(m["label"]), window,
                               lambda f, b=base: ctx.progress(b + f * 0.6 / n), ctx.cancel)
        tracks.append(str(dst))
        g = gains.get(m["label"])
        report_tracks.append({"label": m["label"], "noise_floor_db": round(P.noise_floor_db(envs[m["label"]]), 1),
                              "bleed_reduced_pct": round(float(np.mean(g < -1.0)) * 100, 1) if g is not None else 0.0})
    # ---- 2. équilibrage des voix (niveau de parole de chaque micro, mesuré après nettoyage)
    bal = [0.0] * n
    if s["balance"] and n > 1 and not raw:
        ctx.progress(0.62, "Équilibrage des voix…")
        a, b = int(t0 / P.HOP), int(t1 / P.HOP)
        lv = []
        for i, m in enumerate(mics):
            env_p = M.envelope([tracks[i]], cancel=ctx.cancel)
            mask = speak[m["label"]][a:b] if m["label"] in speak else np.ones(len(env_p), bool)
            lv.append(P.active_level_db(env_p, mask))
        tgt = float(np.mean(lv))
        bal = [float(np.clip(tgt - l, -9.0, 9.0)) for l in lv]
        for r, l, g in zip(report_tracks, lv, bal):
            r["speech_level_db"], r["balance_db"] = round(l, 1), round(g, 1)
    pan = [float(s["pan"].get(m["label"], 0.0)) for m in mics]
    # ---- 3. musique
    music = None
    if with_music and not raw and not window:
        venv = np.max([normalise_env(v[: min(len(x) for x in envs.values())]) for v in envs.values()], axis=0)
        music = _music_clips(store, pid, s, length, venv, work, ctx)
    # ---- 4. niveau voix puis niveau final (-16 LUFS), limiteur, vérification
    ctx.progress(0.7, "Mesure du volume…")
    voice_gain = 0.0
    if music:
        ins, g, lab = P.build_mix(tracks, bal, pan, 0.0, None)
        voice_gain = s["target_lufs"] - P.measure_loudness(ins, g, lab, ctx.cancel)["lufs"]
    ins, g, lab = P.build_mix(tracks, bal, pan, voice_gain, music)
    first = P.measure_loudness(ins, g, lab, ctx.cancel)
    final_gain = s["target_lufs"] - first["lufs"]
    lim = s["tp_db"] - 0.3
    total = music["total_s"] if music else length
    ext = "m4a" if fmt == "m4a" else "wav"
    dst = outdir / f"{name}.{ext}"
    res = {}
    for attempt in range(4):
        ctx.check()
        ctx.progress(0.75 + attempt * 0.05, "Mixage final et limiteur…")
        ins, g, lab = P.build_mix(tracks, bal, pan, voice_gain, music, final_gain, lim)
        codec = ["-c:a", "aac", "-b:a", "192k"] if fmt == "m4a" else ["-c:a", "pcm_s24le"]
        part = dst.with_name(dst.stem + ".part." + ext)
        try:
            run_ffmpeg(ins + ["-filter_complex", g, "-map", f"[{lab}]", "-ar", str(P.SR)] + codec +
                       ["-f", "ipod" if fmt == "m4a" else "wav", str(part)], total, None, ctx.cancel)
            part.replace(dst)
        finally:
            part.unlink(missing_ok=True)
        res = P.file_lufs(str(dst), ctx.cancel)
        err = s["target_lufs"] - res["lufs"]
        over = (res["true_peak"] if res["true_peak"] is not None else -99) - s["tp_db"]
        if abs(err) <= 0.25 and over <= 0.0:
            break
        if over > 0:
            lim -= over + 0.15
        if abs(err) > 0.25:
            final_gain += err
    report = {"file": str(dst), "name": name, "duration_s": round(total, 2), "lufs": res["lufs"],
              "true_peak": res["true_peak"], "lra": res["lra"], "tracks": report_tracks, "music": bool(music),
              "settings": s, "at": now_iso(), "window": window, "raw": raw}
    atomic_write_json(outdir / f"{name}.json", report)
    if name == "final":
        store.mutate(pid, lambda d: d.__setitem__("audio", {"settings": s, "result": {k: v for k, v in report.items() if k != "settings"}}))
    ctx.progress(1.0, f"Terminé : {res['lufs']:.1f} LUFS, pic {res['true_peak']:.1f} dB")
    return report


def run_preview(ctx, store: ProjectStore, pid: str, settings: dict | None, start: float, dur: float = 45.0) -> dict:
    """Aperçu avant/après sur un extrait : deux fichiers au même volume, à comparer à l'écoute."""
    w = (max(0.0, start), max(0.0, start) + max(5.0, min(dur, 120.0)))
    a = run_audio(_Sub(ctx, 0.0, 0.5), store, pid, settings, w, "preview-before", with_music=False, raw=True, fmt="m4a")
    b = run_audio(_Sub(ctx, 0.5, 1.0), store, pid, settings, w, "preview-after", with_music=False, fmt="m4a")
    return {"before": a["file"], "after": b["file"], "window": w, "lufs_before": a["lufs"], "lufs_after": b["lufs"]}


class _Sub:
    """Sous-intervalle de progression d'un contexte de tâche."""
    def __init__(self, ctx, lo, hi):
        self.ctx, self.lo, self.hi, self.cancel = ctx, lo, hi, ctx.cancel

    def progress(self, p, msg=None):
        self.ctx.progress(self.lo + (self.hi - self.lo) * p, msg)

    def check(self):
        self.ctx.check()
