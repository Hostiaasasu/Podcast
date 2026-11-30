"""Liste de coupes : supprime silences et hésitations, coupe aux creux d'énergie, sur la grille des images."""
from __future__ import annotations

import copy

import numpy as np

from ..media import MediaError
from ..transcript import norm

DEFAULTS: dict = {
    "max_pause_s": 0.7,        # une pause plus longue est raccourcie
    "keep_pause_s": 0.25,      # durée conservée d'une pause raccourcie
    "remove_fillers": True,
    "fillers": ["euh", "euhh", "heu", "hum", "hmm", "mmh", "mh", "eh"],
    "pad_s": 0.05,             # marge gardée autour des mots
    "trim_ends": True,         # retire le blanc avant le 1er mot et après le dernier
    "snap_ms": 40,             # les coupes se calent sur le creux d'énergie le plus proche
}


def normalize(raw: dict | None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in s})
    s["max_pause_s"] = float(min(3.0, max(0.2, s["max_pause_s"])))
    s["keep_pause_s"] = float(min(s["max_pause_s"], max(0.05, s["keep_pause_s"])))
    s["pad_s"] = float(min(0.3, max(0.0, s["pad_s"])))
    s["fillers"] = [str(f) for f in s["fillers"]]
    return s


def _snap(t: float, env: np.ndarray | None, lo: float, hi: float, ms: int) -> float:
    if env is None or hi <= lo:
        return min(hi, max(lo, t))
    a = max(lo, t - ms / 1000)
    b = min(hi, t + ms / 1000)
    i0, i1 = int(a * 100), max(int(a * 100) + 1, int(b * 100))
    if i0 >= len(env):
        return min(hi, max(lo, t))
    seg = env[i0:i1 + 1]
    return float((i0 + int(np.argmin(seg))) / 100 + 0.005)


def _to_frames(t: float, pts: np.ndarray) -> float:
    """Première image à t ou après (début de segment : on ne laisse rien du passage coupé)."""
    i = int(np.searchsorted(pts, t - 1e-6))
    return float(pts[min(i, len(pts) - 1)])


def _end_frame(t: float, pts: np.ndarray, protect_from: float) -> float:
    """Fin de segment : dernière image avant t ; mais on ne rogne jamais la parole (protect_from = fin du mot)."""
    i = int(np.searchsorted(pts, t + 1e-6, side="right")) - 1
    f = float(pts[max(i, 0)])
    return f if f >= protect_from - 1e-6 else _to_frames(t, pts)


def _merge(iv: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(iv):
        if b - a < 1e-6:
            continue
        if out and a <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def build_edl(words: list[dict], duration: float, frame_pts: np.ndarray, env: np.ndarray | None,
              settings: dict | None = None) -> dict:
    s = normalize(settings)
    if len(frame_pts) < 2:
        raise MediaError("Impossible de lire les images de la vidéo.")
    pts = np.asarray(frame_pts, dtype=np.float64)
    end_t = float(pts[-1] + np.median(np.diff(pts)))
    end_t = min(end_t, duration) if duration > 0 else end_t
    fset = {norm(f) for f in s["fillers"]} if s["remove_fillers"] else set()
    is_f = [norm(w["w"]) in fset for w in words]
    kept = [w for w, f in zip(words, is_f) if not f]
    if not kept:
        raise MediaError("Aucune parole détectée : lance d'abord l'analyse (transcription) de la vidéo.")
    fillers = [w for w, f in zip(words, is_f) if f]
    pad, keep = s["pad_s"], s["keep_pause_s"]
    first, last = kept[0]["start"], kept[-1]["end"]
    start = max(0.0, first - pad - 0.1) if s["trim_ends"] else 0.0
    stop = min(end_t, last + pad + 0.25) if s["trim_ends"] else end_t
    ivs: list[tuple[float, float, float]] = []       # (début, fin, fin du dernier mot gardé)
    cur, cur_end_word = start, kept[0]["end"]
    for prev, nxt in zip(kept, kept[1:]):
        ga, gb = prev["end"], nxt["start"]
        gap = gb - ga
        fin = [f for f in fillers if f["start"] >= ga - 1e-3 and f["end"] <= gb + 1e-3]
        if gap <= s["max_pause_s"] and not fin:
            continue
        keep_len = 0.10 if fin else keep
        half = min(pad + keep_len / 2, gap / 2)
        ea, sb = ga + half, gb - half
        lo_e, hi_e, lo_s, hi_s = ga, gb, ga, gb
        if fin:      # la coupe englobe toute l'hésitation, sans toucher les mots voisins
            fa, fb = min(f["start"] for f in fin), max(f["end"] for f in fin)
            ea, sb = min(ea, fa - 0.01), max(sb, fb + 0.01)
            hi_e, lo_s = fa - 0.005, fb + 0.005
            ea, sb = max(ea, ga + 0.01), min(sb, gb - 0.01)
        ea = _snap(ea, env, lo_e, max(lo_e, hi_e), s["snap_ms"])
        sb = _snap(sb, env, min(lo_s, hi_s), hi_s, s["snap_ms"])
        if sb <= ea:
            continue
        ivs.append((cur, ea, ga))
        cur = sb
    ivs.append((cur, stop, last))
    segs = _merge([(_to_frames(a, pts), end_t if b >= end_t - 1e-6 else _end_frame(b, pts, we)) for a, b, we in ivs])
    return _finish(segs, end_t, words, is_f, s)


def _finish(segs: list[tuple[float, float]], end_t: float, words: list[dict], is_f: list[bool], s: dict) -> dict:
    removed, prev = [], 0.0
    for a, b in segs + [(end_t, end_t)]:
        if a - prev > 1e-3:
            txt = [w["w"] for w, f in zip(words, is_f) if f and w["start"] >= prev - 1e-3 and w["end"] <= a + 1e-3]
            removed.append({"a": round(prev, 3), "b": round(a, 3), "kind": "filler" if txt else "silence",
                            "text": " ".join(txt)})
        prev = b
    out_len = sum(b - a for a, b in segs)
    return {"settings": s, "duration": round(end_t, 3),
            "segments": [{"a": round(a, 4), "b": round(b, 4)} for a, b in segs],
            "removed": removed,
            "stats": {"original_s": round(end_t, 2), "final_s": round(out_len, 2),
                      "removed_pct": round(100 * (1 - out_len / end_t), 1) if end_t else 0.0,
                      "cuts": max(0, len(segs) - 1),
                      "fillers_removed": sum(1 for r in removed if r["kind"] == "filler"),
                      "silences_removed": sum(1 for r in removed if r["kind"] == "silence")}}


def apply_restore(edl: dict, restore: list[float], pts: np.ndarray, words: list[dict]) -> dict:
    """Remet des passages retirés (clés = début `a` des passages retirés)."""
    if not restore:
        return edl
    want = {round(float(x), 3) for x in restore}
    segs = [(s["a"], s["b"]) for s in edl["segments"]]
    for r in edl["removed"]:
        if round(r["a"], 3) in want:
            segs.append((_to_frames(r["a"], pts), _to_frames(r["b"], pts)))
    fset = {norm(f) for f in edl["settings"]["fillers"]}
    is_f = [norm(w["w"]) in fset for w in words]
    return _finish(_merge(segs), edl["duration"], words, is_f, edl["settings"])


def out_times(segments: list[dict]) -> list[float]:
    """Début (en secondes) de chaque segment dans la vidéo finale."""
    t, res = 0.0, []
    for s in segments:
        res.append(t)
        t += s["b"] - s["a"]
    return res


def map_words(words: list[dict], segments: list[dict]) -> list[dict]:
    """Mots avec leurs horodatages dans la vidéo finale (les mots coupés disparaissent)."""
    starts = out_times(segments)
    a = np.array([s["a"] for s in segments])
    out = []
    for w in words:
        i = int(np.searchsorted(a, w["start"] + 1e-4, side="right")) - 1
        if i < 0 or i >= len(segments):
            continue
        s = segments[i]
        if w["start"] >= s["b"] - 1e-3:
            continue
        ns = starts[i] + max(0.0, w["start"] - s["a"])
        ne = starts[i] + min(s["b"] - s["a"], w["end"] - s["a"])
        if ne > ns:
            out.append(dict(w, start=round(ns, 3), end=round(ne, 3)))
    return out
