"""Traitement audio « pro » : nettoyage par piste, anti-diaphonie, équilibrage, mixage -16 LUFS, musique.

Principe : tout ce qui est « intelligent » (porte anti-diaphonie, ducking de la musique) est calculé ici à
partir des enveloppes de niveau, puis appliqué par ffmpeg (`amultiply`) sur l'audio en pleine qualité.
Le travail est découpé en étapes mises en cache : changer la musique ou le volume ne refait pas le nettoyage.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import threading
from pathlib import Path
from typing import Callable

import numpy as np

from .. import media as M
from ..media import Cancelled, MediaError, ffmpeg_exe, run_ffmpeg
from ..transcribe.run import normalise_env

SR = 48000
HOP = 0.01          # pas des enveloppes (100 Hz)
GAIN_SR = 2000      # fréquence des courbes de gain envoyées à ffmpeg (ré-échantillonnées à 48 kHz)

REQUIRED_FILTERS = ["highpass", "afftdn", "deesser", "equalizer", "acompressor", "alimiter", "ebur128",
                    "amultiply", "amix", "pan", "aresample", "aformat", "volume", "adelay", "afade", "atrim"]

# ----------------------------------------------------------------------------- réglages
DEFAULTS: dict = {
    "hp_hz": 80,             # filtre passe-haut (grondements, souffle de table)
    "denoise_db": 10,        # réduction de bruit (0 = off) ; > 15 = artefacts possibles
    "deesser": 0.4,          # 0 = off … 1 = fort
    "eq_mud_db": -1.5,       # creux à 250 Hz (voix « boîte »)
    "eq_presence_db": 1.0,   # présence à 3,5 kHz
    "comp_threshold_db": -20.0,
    "comp_ratio": 2.5,
    "bleed_db": 12,          # atténuation d'un micro quand l'autre domine (0 = off)
    "gate_noise_db": 0,      # atténuation du bruit de salle entre les phrases (0 = off ; 6-10 max)
    "balance": True,         # égalise le niveau des voix
    "target_lufs": -16.0,
    "tp_db": -1.0,
    "pan": {},               # {"Kays": -0.3, "Hugo": 0.3}
    "music": {"intro_id": None, "outro_id": None, "bed_id": None, "level_lufs": -18.0,
              "bed_db": -14.0, "duck_db": 14.0, "intro_overlap_s": 4.0, "outro_overlap_s": 3.0},
}

PRESETS: dict[str, dict] = {
    "Naturel (recommandé)": {"hp_hz": 80, "denoise_db": 8, "deesser": 0.4, "eq_mud_db": -1.0,
                             "eq_presence_db": 1.0, "comp_threshold_db": -20, "comp_ratio": 2.2, "bleed_db": 10},
    "Podcast pro": {"hp_hz": 90, "denoise_db": 12, "deesser": 0.6, "eq_mud_db": -2.0, "eq_presence_db": 2.0,
                    "comp_threshold_db": -22, "comp_ratio": 3.0, "bleed_db": 14},
    "Pièce difficile (bruit / diaphonie)": {"hp_hz": 100, "denoise_db": 16, "deesser": 0.5, "eq_mud_db": -2.0,
                                            "eq_presence_db": 1.0, "comp_threshold_db": -22, "comp_ratio": 3.0,
                                            "bleed_db": 18, "gate_noise_db": 8},
    "Minimal (niveau seulement)": {"hp_hz": 70, "denoise_db": 0, "deesser": 0, "eq_mud_db": 0, "eq_presence_db": 0,
                                   "comp_threshold_db": 0, "comp_ratio": 1.0, "bleed_db": 0},
}

LIMITS = {"hp_hz": (20, 300), "denoise_db": (0, 30), "deesser": (0, 1), "eq_mud_db": (-6, 3),
          "eq_presence_db": (-3, 6), "comp_threshold_db": (-40, 0), "comp_ratio": (1, 8), "bleed_db": (0, 30),
          "gate_noise_db": (0, 15), "target_lufs": (-24, -10), "tp_db": (-3, -0.1)}


def normalize_settings(raw: dict | None) -> dict:
    s = json.loads(json.dumps(DEFAULTS))
    raw = raw or {}
    for k, v in raw.items():
        if k == "music" and isinstance(v, dict):
            s["music"].update({kk: vv for kk, vv in v.items() if kk in s["music"]})
        elif k in s and k != "music":
            s[k] = v
    for k, (lo, hi) in LIMITS.items():
        try:
            s[k] = min(hi, max(lo, float(s[k])))
        except (TypeError, ValueError):
            raise MediaError(f"Réglage invalide : {k}.")
    s["balance"] = bool(s["balance"])
    return s


# ----------------------------------------------------------------------------- courbes de gain
def dilate(mask: np.ndarray, back: int, fwd: int) -> np.ndarray:
    """Vrai si le masque est vrai quelque part dans [i-back, i+fwd]."""
    n = len(mask)
    c = np.concatenate([[0], np.cumsum(mask.astype(np.int64))])
    i = np.arange(n)
    return (c[np.clip(i + fwd + 1, 0, n)] - c[np.clip(i - back, 0, n)]) > 0


def smooth(target_db: np.ndarray, down_tau: float, up_tau: float, dt: float = HOP) -> np.ndarray:
    """Lissage asymétrique d'une courbe en dB (descente : down_tau, remontée : up_tau)."""
    out = np.empty(len(target_db), dtype=np.float64)
    if not len(target_db):
        return out
    kd = 1 - math.exp(-dt / max(down_tau, 1e-4))
    ku = 1 - math.exp(-dt / max(up_tau, 1e-4))
    g = float(target_db[0])
    for i, t in enumerate(target_db.tolist()):
        g += (t - g) * (kd if t < g else ku)
        out[i] = g
    return out


def _movavg(x: np.ndarray, k: int) -> np.ndarray:
    c = np.concatenate([[0.0], np.cumsum(x)])
    i = np.arange(len(x))
    lo, hi = np.clip(i - k // 2, 0, len(x)), np.clip(i + k // 2 + 1, 0, len(x))
    return (c[hi] - c[lo]) / np.maximum(hi - lo, 1)


def bleed_gains(envs: dict[str, np.ndarray], bleed_db: float, gate_noise_db: float = 0.0
                ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Gain (dB, 100 Hz) par micro : atténué quand l'autre micro domine nettement (diaphonie),
    et, en option, légèrement baissé quand personne ne parle.

    Anticipe les débuts de mots (30 ms), les garde (100 ms) et se referme doucement (120 ms) :
    on ne coupe ni les attaques ni les fins de phrases.
    Renvoie aussi, par micro, le masque « ce micro parle seul ou en premier » (pour l'équilibrage).
    """
    labels = list(envs)
    n = min(len(v) for v in envs.values())
    sm = {k: _movavg(normalise_env(v[:n]).astype(np.float64), 5) for k, v in envs.items()}
    TH = 0.06      # ≈ -24 dB sous le niveau de parole du micro
    gains, speak = {}, {}
    for k in labels:
        mine = sm[k]
        others = [sm[j] for j in labels if j != k]
        oth = np.max(others, axis=0) if others else np.zeros(n)
        mine_on, oth_on = mine > TH, oth > TH
        d = 20 * np.log10((mine + 1e-4) / (oth + 1e-4))
        bleed = oth_on & (d < -8) if bleed_db > 0 else np.zeros(n, bool)
        quiet = (~mine_on) & (~oth_on)
        red = np.zeros(n)
        red[bleed] = bleed_db
        if gate_noise_db > 0:
            red[quiet & ~bleed] = gate_noise_db
        opened = dilate(red == 0, back=10, fwd=3)
        target = np.where(opened, 0.0, -red)
        gains[k] = smooth(target, down_tau=0.12, up_tau=0.01)
        speak[k] = mine_on & ~bleed
    return gains, speak


def duck_curve(voice_env: np.ndarray, offset_steps: int, total_steps: int, duck_db: float) -> np.ndarray:
    """Courbe (dB) sur toute la durée du montage : la musique baisse avant et pendant la parole."""
    act = np.zeros(total_steps, dtype=bool)
    v = normalise_env(voice_env) > 0.08
    end = min(total_steps, offset_steps + len(v))
    act[offset_steps:end] = v[: end - offset_steps]
    held = dilate(act, back=80, fwd=25)          # garde 0,8 s après, anticipe de 0,25 s
    return smooth(np.where(held, -duck_db, 0.0), down_tau=0.15, up_tau=1.0)


def write_gain(db_curve: np.ndarray, path: Path, t0: float, t1: float) -> None:
    """Écrit une courbe de gain (linéaire) à 2 kHz, de t0 à t1 (+1 s de marge)."""
    t = np.arange(t0, t1 + 1.0, 1.0 / GAIN_SR)
    x = np.interp(t / HOP, np.arange(len(db_curve)), db_curve) if len(db_curve) else np.zeros(len(t))
    np.power(10.0, x / 20.0).astype("<f4").tofile(str(path))


# ----------------------------------------------------------------------------- ffmpeg
_FILTERS: str | None = None


def check_filters() -> None:
    global _FILTERS
    if _FILTERS is None:
        _FILTERS = subprocess.run([ffmpeg_exe(), "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    missing = [f for f in REQUIRED_FILTERS if not re.search(rf"\s{f}\s", _FILTERS)]
    if missing:
        raise MediaError("Ton ffmpeg ne contient pas les filtres audio nécessaires (" + ", ".join(missing) +
                         "). Relance install.sh (il installe un ffmpeg complet).")


def _capture(cmd: list[str], cancel: threading.Event | None) -> tuple[int, str]:
    """Lance une commande, renvoie (code, stderr) ; tue le processus si `cancel` est levé."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    done = threading.Event()

    def watch():
        while not done.is_set():
            if cancel is not None and cancel.is_set():
                proc.kill()
                return
            done.wait(0.2)
    threading.Thread(target=watch, daemon=True).start()
    try:
        err = proc.stderr.read()
        proc.wait()
    finally:
        done.set()
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    return proc.returncode, err


def measure_loudness(inputs: list[str], graph: str, label: str, cancel: threading.Event | None = None) -> dict:
    """Mesure LUFS intégré et pic réel (true peak) du flux `label` d'un graphe filtre."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-nostats"] + inputs + \
        ["-filter_complex", f"{graph};[{label}]ebur128=peak=true[__m]", "-map", "[__m]", "-f", "null", "-"]
    rc, err = _capture(cmd, cancel)
    if rc != 0:
        raise MediaError(M._friendly(err))
    summ = err.split("Summary:")[-1]
    i = re.search(r"I:\s+(-?\d+(?:\.\d+)?) LUFS", summ)
    tp = re.search(r"Peak:\s+(-?\d+(?:\.\d+)?) dBFS", summ)
    lra = re.search(r"LRA:\s+(-?\d+(?:\.\d+)?) LU", summ)
    if not i:
        raise MediaError("Mesure du volume impossible (audio vide ?).")
    return {"lufs": float(i[1]), "true_peak": float(tp[1]) if tp else None, "lra": float(lra[1]) if lra else None}


def file_lufs(path: str, cancel: threading.Event | None = None) -> dict:
    return measure_loudness(["-i", str(path)], "[0:a]anull[x]", "x", cancel)


def _lin(db: float) -> float:
    return 10 ** (db / 20.0)


def track_chain(s: dict, noise_floor_db: float) -> tuple[str, str]:
    """(avant porte, après porte) : les filtres ffmpeg d'une piste, selon les réglages."""
    pre = [f"highpass=f={s['hp_hz']:.0f}:poles=2"]
    if s["denoise_db"] > 0:
        pre.append(f"afftdn=nr={s['denoise_db']:.1f}:nf={noise_floor_db:.1f}:tn=1")
    post = []
    if s["deesser"] > 0:
        post.append(f"deesser=i={min(1.0, s['deesser']):.2f}:m=0.5:f=0.5")
    if abs(s["eq_mud_db"]) > 0.05:
        post.append(f"equalizer=f=250:width_type=q:w=1:g={s['eq_mud_db']:.1f}")
    if abs(s["eq_presence_db"]) > 0.05:
        post.append(f"equalizer=f=3500:width_type=q:w=1:g={s['eq_presence_db']:.1f}")
    if s["comp_ratio"] > 1.05:
        post.append(f"acompressor=threshold={_lin(s['comp_threshold_db']):.5f}:ratio={s['comp_ratio']:.2f}"
                    ":attack=15:release=150:knee=4")
    return ",".join(pre), ",".join(post) or "anull"


def noise_floor_db(env: np.ndarray) -> float:
    return float(np.clip(20 * np.log10(max(np.percentile(env, 5), 1e-6)) + 1.5, -75, -30))


def render_track(src: str, dst: Path, s: dict, env: np.ndarray, gain_db: np.ndarray | None, window: tuple[float, float] | None,
                 on_progress=None, cancel=None) -> None:
    """Nettoie une piste (passe-haut, bruit, porte anti-diaphonie, de-esser, EQ, compresseur) -> FLAC 24 bits."""
    pre, post = track_chain(s, noise_floor_db(env))
    t0, t1 = window if window else (0.0, M.probe(src).duration)
    seek = ["-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}"] if window else []
    fmt = f"aresample={SR},aformat=sample_fmts=fltp:sample_rates={SR}:channel_layouts=mono"
    args = seek + ["-i", str(src)]
    if gain_db is not None and s["bleed_db"] + s["gate_noise_db"] > 0:
        gf = dst.with_suffix(".gain.f32")
        write_gain(gain_db, gf, t0, t1)
        args += ["-f", "f32le", "-ar", str(GAIN_SR), "-ac", "1", "-i", str(gf)]
        graph = (f"[0:a]{fmt},{pre}[a0];[1:a]aresample={SR},aformat=sample_fmts=fltp:sample_rates={SR}:"
                 f"channel_layouts=mono[g];[a0][g]amultiply,{post}[out]")
    else:
        gf = None
        graph = f"[0:a]{fmt},{pre},{post}[out]"
    part = dst.with_name(dst.stem + ".part.flac")
    try:
        run_ffmpeg(args + ["-filter_complex", graph, "-map", "[out]", "-c:a", "flac", "-sample_fmt", "s32",
                           "-f", "flac", str(part)], t1 - t0, on_progress, cancel)
        part.replace(dst)
    finally:
        part.unlink(missing_ok=True)
        if gf:
            gf.unlink(missing_ok=True)


def active_level_db(env: np.ndarray, mask: np.ndarray) -> float:
    n = min(len(env), len(mask))
    e, m = env[:n], mask[:n]
    sel = e[m & (e > 1e-5)]
    if sel.size < 50:
        sel = e[e > 1e-5]
    return float(20 * np.log10(np.median(sel))) if sel.size else -60.0


# ----------------------------------------------------------------------------- mixage
def build_mix(tracks: list[str], balance_db: list[float], pan: list[float], voice_gain_db: float,
              music: dict | None, final_gain_db: float = 0.0, limiter_db: float | None = None,
              gain_files: dict | None = None) -> tuple[list[str], str, str]:
    """Graphe ffmpeg : voix (équilibrées, panoramiquées) + musique (ducking) -> sortie stéréo."""
    inputs: list[str] = []
    for t in tracks:
        inputs += ["-i", str(t)]
    n = len(tracks)
    parts = []
    for i in range(n):
        p = max(-1.0, min(1.0, pan[i]))
        gl, gr = _lin(balance_db[i]) * (1 - max(p, 0)) , _lin(balance_db[i]) * (1 + min(p, 0))
        parts.append(f"[{i}:a]aresample={SR},aformat=sample_fmts=fltp:sample_rates={SR}:channel_layouts=mono,"
                     f"pan=stereo|c0={gl:.5f}*c0|c1={gr:.5f}*c0[v{i}]")
    if n == 1:
        parts.append(f"[v0]volume={voice_gain_db:.3f}dB[voice]")
    else:
        parts.append("".join(f"[v{i}]" for i in range(n)) + f"amix=inputs={n}:normalize=0,volume={voice_gain_db:.3f}dB[voice]")
    mix_labels = ["voice"]
    if music:
        dv = music["voice_delay_s"]
        parts.append(f"[voice]adelay={int(round(dv * SR))}S:all=1[vd]")
        mix_labels = ["vd"]
        idx = n
        for kind in ("intro", "outro", "bed"):
            m = music.get(kind)
            if not m:
                continue
            loop = ["-stream_loop", "-1"] if kind == "bed" else []
            inputs += loop + ["-i", str(m["path"])]
            gi = idx
            inputs += ["-f", "f32le", "-ar", str(GAIN_SR), "-ac", "1", "-i", str(m["gain_file"])]
            fade = f",afade=t=out:st={max(0.0, m['length_s'] - 2.5):.3f}:d=2.5" if kind in ("outro", "bed") else ""
            delay = f",adelay={int(round(m['start_s'] * SR))}S:all=1" if m["start_s"] > 0 else ""
            parts.append(f"[{gi}:a]aresample={SR},aformat=sample_fmts=fltp:sample_rates={SR}:channel_layouts=stereo,"
                         f"atrim=end={m['length_s']:.3f},volume={m['gain_db']:.3f}dB{fade}[{kind}r]")
            parts.append(f"[{gi + 1}:a]aresample={SR},aformat=sample_fmts=fltp:sample_rates={SR}:channel_layouts=mono[{kind}g]")
            parts.append(f"[{kind}r][{kind}g]amultiply{delay}[{kind}]")
            mix_labels.append(kind)
            idx = gi + 2
        parts.append("".join(f"[{l}]" for l in mix_labels) + f"amix=inputs={len(mix_labels)}:normalize=0:duration=longest[mixed]")
        last = "mixed"
    else:
        last = "voice"
    tail = f"[{last}]volume={final_gain_db:.3f}dB"
    if limiter_db is not None:
        tail += f",alimiter=limit={_lin(limiter_db):.5f}:attack=5:release=60:level=0"
    parts.append(tail + "[out]")
    return inputs, ";".join(parts), "out"
