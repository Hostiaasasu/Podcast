"""Réalisateur automatique : choisit la caméra selon qui parle, avec des règles anti-saccades.

- un seul qui parle      -> serré sur cette personne
- les deux (vraiment)    -> plan large
- long monologue         -> petit plan large de « respiration »
- interjections (« mm »)  -> ignorées : on ne change pas de plan pour 1 s
- durée minimale d'un plan, coupes un peu AVANT la prise de parole
- zoom léger sur les moments d'emphase (pics de voix), jamais plus d'un toutes les ~9 s
"""
from __future__ import annotations

import copy

import numpy as np

from ..audio import process as P
from ..media import MediaError
from ..transcribe.run import normalise_env

HOP = 0.01
NONE, WIDE = -2, -1

DEFAULTS: dict = {
    "min_shot_s": 2.0,         # durée minimale d'un plan
    "min_speak_s": 0.9,        # une prise de parole plus courte ne change pas de plan
    "overlap_min_s": 0.8,      # voix superposées au moins aussi longtemps -> plan large
    "lead_s": 0.15,            # on coupe un peu avant que la personne ne parle
    "breather_every_s": 14.0,  # long monologue : plan large de respiration
    "breather_len_s": 2.5,
    "zoom_pct": 7.0,           # zoom léger sur les moments d'emphase (0 = aucun)
    "zoom_every_min_s": 9.0,
    "emphasis_sigma": 1.2,
    "trim_ends": True,         # retire le blanc avant la 1re parole et après la dernière
    "allow_wide": True,        # False (clips verticaux) : jamais de plan large, on reste sur celui qui parle
}


def normalize(raw: dict | None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in s})
    lim = {"min_shot_s": (1.0, 8.0), "min_speak_s": (0.3, 3.0), "overlap_min_s": (0.3, 4.0), "lead_s": (0.0, 0.5),
           "breather_every_s": (6.0, 120.0), "breather_len_s": (1.5, 6.0), "zoom_pct": (0.0, 20.0),
           "zoom_every_min_s": (3.0, 60.0), "emphasis_sigma": (0.3, 4.0)}
    for k, (lo, hi) in lim.items():
        try:
            s[k] = float(min(hi, max(lo, float(s[k]))))
        except (TypeError, ValueError):
            raise MediaError(f"Réglage invalide : {k}.")
    s["trim_ends"] = bool(s["trim_ends"])
    s["allow_wide"] = bool(s["allow_wide"])
    return s


# ----------------------------------------------------------------------------- masques
def runs(mask: np.ndarray) -> list[tuple[int, int]]:
    m = np.concatenate([[False], mask.astype(bool), [False]])
    d = np.diff(m.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def fill_gaps(mask: np.ndarray, max_gap: int) -> np.ndarray:
    out = mask.copy()
    rs = runs(mask)
    for (a0, b0), (a1, b1) in zip(rs, rs[1:]):
        if a1 - b0 <= max_gap:
            out[b0:a1] = True
    return out


def drop_short(mask: np.ndarray, min_len: int) -> np.ndarray:
    out = mask.copy()
    for a, b in runs(mask):
        if b - a < min_len:
            out[a:b] = False
    return out


def _norm(env: np.ndarray, ref: float | None) -> np.ndarray:
    """Niveau relatif à la parole du micro. `ref` = niveau de référence de TOUT l'épisode (indispensable sur un extrait :
    normaliser sur la fenêtre seule ferait passer la diaphonie d'un micro silencieux pour de la parole)."""
    return normalise_env(env) if ref is None else env / (ref + 1e-9)


def activity(envs: dict[str, np.ndarray], p: dict, ref: dict[str, float] | None = None) -> dict[str, np.ndarray]:
    """Qui parle quand, pour choisir une caméra : celui qui DOMINE (≥ 3 dB de plus que l'autre micro) et qui est audible ;
    les deux ne sont « actifs » ensemble que si leurs niveaux sont comparables (une diaphonie, même forte, reste plus basse que la voix d'origine).

    Niveaux normalisés par micro, lissés sur 100 ms ; micro-interjections et trous de moins de 0,4 s lissés.
    """
    n = min(len(v) for v in envs.values())
    norm = {k: P._movavg(_norm(v[:n], (ref or {}).get(k)).astype(np.float64), 10) for k, v in envs.items()}
    out = {}
    for k, x in norm.items():
        others = np.max([y for j, y in norm.items() if j != k], axis=0) if len(norm) > 1 else np.zeros(n)
        both = (x > 0.35) & (others > 0.35) & (np.minimum(x, others) >= 0.65 * np.maximum(x, others))   # voix de force comparable
        m = ((x > 0.15) & (x > 1.4 * others)) | both
        out[k] = drop_short(fill_gaps(m, int(0.4 / HOP)), int(p["min_speak_s"] / HOP))
    return out


def state_sequence(act: dict[str, np.ndarray], overlap_min: int, wide: bool = True) -> tuple[np.ndarray, list[str]]:
    labels = list(act)
    n = min(len(m) for m in act.values())
    arr = np.stack([act[k][:n] for k in labels])
    cnt = arr.sum(0)
    st = np.full(n, NONE, dtype=np.int16)
    one = cnt == 1
    st[one] = np.argmax(arr[:, one], axis=0)
    for a, b in runs(cnt >= 2):
        if wide and b - a >= overlap_min:
            st[a:b] = WIDE
    last = NONE
    for i in range(n):                         # les « trous » gardent le plan précédent
        if st[i] == NONE:
            st[i] = last
        else:
            last = st[i]
    first = next((int(v) for v in st if v != NONE), 0)
    st[st == NONE] = first
    return st, labels


def _segments(st: np.ndarray) -> list[list[int]]:
    segs, a = [], 0
    for i in range(1, len(st) + 1):
        if i == len(st) or st[i] != st[a]:
            segs.append([int(st[a]), a, i])
            a = i
    return segs


def _merge_same(segs: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for s in segs:
        if out and out[-1][0] == s[0]:
            out[-1][2] = s[2]
        else:
            out.append(list(s))
    return out


def enforce_min_shot(segs: list[list[int]], min_len: int) -> list[list[int]]:
    segs = _merge_same(segs)
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for i, (stt, a, b) in enumerate(segs):
            if b - a < min_len:
                if i == 0:
                    segs[1][1] = a
                else:
                    segs[i - 1][2] = b
                del segs[i]
                segs = _merge_same(segs)
                changed = True
                break
    return segs


# ----------------------------------------------------------------------------- caméras
def _covers(avail: dict, cam: str, a: float, b: float) -> float:
    t0, t1 = avail.get(cam, (0.0, 1e9))
    return max(0.0, min(b, t1) - max(a, t0)) / max(b - a, 1e-9)


def pick_camera(prefs: list[str | None], avail: dict, a: float, b: float) -> str | None:
    best, best_c = None, 0.0
    for c in prefs:
        if not c:
            continue
        cv = _covers(avail, c, a, b)
        if cv >= 0.999:
            return c
        if cv > best_c:
            best, best_c = c, cv
    return best


def emphasis_zooms(shots: list[dict], envs: dict[str, np.ndarray], act: dict[str, np.ndarray], p: dict,
                   ref: dict[str, float] | None = None) -> list[dict]:
    if p["zoom_pct"] <= 0:
        return []
    ev: list[dict] = []
    stats = {}
    for k, e in envs.items():
        L = P._movavg(_norm(e, (ref or {}).get(k)).astype(np.float64), 30)
        a = act.get(k)
        sel = L[: len(a)][a[: len(L)]] if a is not None and a.any() else L
        stats[k] = (L, float(sel.mean()), float(sel.std() + 1e-9))
    last = -1e9
    for sh in shots:
        k = sh.get("speaker")
        if k not in stats or (sh["kind"] != "close" and not sh.get("speaker")):
            continue
        L, mu, sd = stats[k]
        i0, i1 = int((sh["a"] + 0.8) / HOP), int((sh["b"] - 1.8) / HOP)
        if i1 <= i0:
            continue
        seg = L[i0:i1]
        thr = mu + p["emphasis_sigma"] * sd
        cand = [(float(seg[j]), i0 + j) for j in range(1, len(seg) - 1)
                if seg[j] > thr and seg[j] >= seg[max(0, j - 50): j + 50].max() - 1e-12]
        for _, i in sorted(cand, reverse=True):
            t = i * HOP
            if t - last >= p["zoom_every_min_s"] and all(abs(t - z["t"]) >= p["zoom_every_min_s"] for z in ev):
                ev.append({"t": round(t, 2), "amp": p["zoom_pct"] / 100.0, "up": 0.45, "hold": 1.2, "down": 0.8})
                last = t
    return sorted(ev, key=lambda z: z["t"])


# ----------------------------------------------------------------------------- plan complet
def build_plan(envs: dict[str, np.ndarray], cams: dict, avail: dict, duration: float, fps: float,
               settings: dict | None = None, ref: dict[str, float] | None = None) -> dict:
    """cams = {"wide": id|None, "close": {label: id}} ; avail = {id: (t0, t1)} sur la ligne de temps des micros."""
    p = normalize(settings)
    if not envs:
        raise MediaError("Il faut au moins un micro (WAV) pour décider qui parle.")
    if not cams.get("wide") and not cams.get("close"):
        raise MediaError("Aucune caméra n'est attribuée (plan large / serré).")
    act = activity(envs, p, ref)
    st, labels = state_sequence(act, int(p["overlap_min_s"] / HOP), wide=p["allow_wide"])
    segs = enforce_min_shot(_segments(st), int(p["min_shot_s"] / HOP))
    n = len(st)
    # ---- coupes un peu avant la prise de parole (sans raccourcir le plan précédent sous le minimum)
    lead, mn = int(p["lead_s"] / HOP), int(p["min_shot_s"] / HOP)
    for i in range(len(segs) - 1):
        t = segs[i][2] - lead
        if t >= segs[i][1] + mn:
            segs[i][2] = segs[i + 1][1] = t
    # ---- début/fin
    first_i = min((m.argmax() for m in act.values() if m.any()), default=0)
    last_i = max((len(m) - 1 - m[::-1].argmax() for m in act.values() if m.any()), default=n - 1)
    t0 = max(0.0, first_i * HOP - 0.6) if p["trim_ends"] else 0.0
    t1 = min(duration, last_i * HOP + 0.9) if p["trim_ends"] else duration
    # ---- plans (secondes) + respirations
    mixed = np.max([_norm(v[:n], (ref or {}).get(k)) for k, v in envs.items()], axis=0)
    mixed = P._movavg(mixed.astype(np.float64), 15)
    shots: list[dict] = []
    for stt, a, b in segs:
        a_s, b_s = max(a * HOP, t0), min(b * HOP, t1)
        if b_s - a_s < 1e-6:
            continue
        kind = "wide" if stt == WIDE else "close"
        spk = None if stt == WIDE else labels[stt]
        every, blen = p["breather_every_s"], p["breather_len_s"]
        cur = a_s
        if kind == "close" and p["allow_wide"]:
            while True:                       # une respiration toutes les ~14 s, décalée si le reste serait trop court
                pos = cur + every
                if pos + blen > b_s - p["min_shot_s"]:
                    pos = b_s - p["min_shot_s"] - blen
                    if pos - cur < 0.6 * every:
                        break
                lo = int(max(cur + p["min_shot_s"], pos - 1.0) / HOP)
                hi = int(min(b_s - p["min_shot_s"] - blen, pos + 1.0) / HOP)
                if hi > lo:
                    pos = (lo + int(np.argmin(mixed[lo:hi]))) * HOP        # on respire dans un creux de voix
                if pos - cur < p["min_shot_s"] or pos + blen > b_s - p["min_shot_s"] + 1e-9:
                    break
                shots.append({"a": cur, "b": pos, "kind": "close", "speaker": spk, "why": f"{spk} parle"})
                shots.append({"a": pos, "b": pos + blen, "kind": "wide", "speaker": None, "why": "respiration"})
                cur = pos + blen
        shots.append({"a": cur, "b": b_s, "kind": kind, "speaker": spk,
                      "why": "voix superposées" if kind == "wide" else f"{spk} parle"})
    # ---- caméras (+ repli si une caméra n'existe pas / n'a pas d'images à cet instant)
    out: list[dict] = []
    for sh in shots:
        close = cams.get("close", {})
        if sh["kind"] == "wide":
            prefs = [cams.get("wide")] + list(close.values())
        else:
            prefs = [close.get(sh["speaker"]), cams.get("wide")] + list(close.values())
        cam = pick_camera(prefs, avail, sh["a"], sh["b"])
        if cam is None:
            continue
        kind = "wide" if cam == cams.get("wide") else "close"
        if kind == "wide":
            speaker = None if p["allow_wide"] else sh["speaker"]       # clips : on garde qui parle (cadrage sur son visage)
        else:
            speaker = next((l for l, c in close.items() if c == cam), sh["speaker"])
        item = dict(sh, cam=cam, kind=kind, speaker=speaker)
        if out and out[-1]["cam"] == cam and abs(out[-1]["b"] - item["a"]) < 1e-6:
            out[-1]["b"] = item["b"]
        else:
            out.append(item)
    # ---- grille des images de sortie
    fr = 1.0 / fps
    for sh in out:
        sh["a"], sh["b"] = round(round(sh["a"] / fr) * fr, 4), round(round(sh["b"] / fr) * fr, 4)
    for prev, nxt in zip(out, out[1:]):
        nxt["a"] = prev["b"] = max(prev["a"] + fr, min(prev["b"], nxt["a"]))
    out = [s for s in out if s["b"] - s["a"] >= fr / 2]
    if not out:
        raise MediaError("Aucun plan possible : vérifie que les caméras sont synchronisées.")
    zooms = emphasis_zooms(out, envs, act, p, ref)
    dur = out[-1]["b"] - out[0]["a"]
    wide_s = sum(s["b"] - s["a"] for s in out if s["kind"] == "wide")
    return {"settings": p, "shots": out, "zooms": zooms, "trim": [out[0]["a"], out[-1]["b"]], "fps": fps,
            "activity": {k: [(a * HOP, b * HOP) for a, b in runs(m)] for k, m in act.items()},
            "stats": {"shots": len(out), "duration_s": round(dur, 2), "wide_pct": round(100 * wide_s / dur, 1) if dur else 0.0,
                      "avg_shot_s": round(dur / len(out), 2), "cuts_per_min": round(60 * (len(out) - 1) / dur, 1) if dur else 0.0,
                      "zooms": len(zooms)}}


def validate_shots(shots: list[dict], cam_ids: set[str], duration: float) -> list[dict]:
    """Contrôle les plans modifiés à la main (ordre, trous, caméras connues) ; messages en français."""
    if not shots:
        raise MediaError("Le montage est vide.")
    out = []
    for i, s in enumerate(shots):
        try:
            a, b = float(s["a"]), float(s["b"])
        except (KeyError, TypeError, ValueError):
            raise MediaError(f"Plan {i + 1} invalide.")
        if s.get("cam") not in cam_ids:
            raise MediaError(f"Plan {i + 1} : caméra inconnue.")
        if b - a < 0.2:
            raise MediaError(f"Plan {i + 1} : trop court (moins de 0,2 s).")
        if a < -1e-6 or b > duration + 0.05:
            raise MediaError(f"Plan {i + 1} : en dehors de la durée de l'épisode.")
        if out and abs(a - out[-1]["b"]) > 0.02:
            raise MediaError(f"Plan {i + 1} : trou ou chevauchement avec le plan précédent.")
        out.append({"a": round(a, 4), "b": round(b, 4), "cam": s["cam"], "kind": s.get("kind", "close"),
                    "speaker": s.get("speaker"), "why": s.get("why", "manuel")})
    return out
