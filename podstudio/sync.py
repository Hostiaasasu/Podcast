"""Synchronisation audio/vidéo par corrélation du son, avec correction de dérive.

Modèle : temps_caméra = offset_s + scale * temps_micro.
 1. Corrélation grossière des enveloppes d'énergie (100 Hz) sur tout le fichier.
 2. Affinage GCC-PHAT sur des fenêtres de 20 s réparties dans l'épisode.
 3. Ajustement linéaire -> offset + dérive (scale), puis 2e passe resserrée.
 Secours : détection des bips de synchro (début/fin) si le son caméra est trop différent.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field

import numpy as np

from .media import Cancelled, decode_pcm, stream_blocks

HOP = 0.01      # pas de l'enveloppe (s)
SR = 8000       # fréquence de travail pour l'affinage


@dataclass
class SyncResult:
    offset_s: float = 0.0
    scale: float = 1.0
    confidence: float = 0.0       # score de la corrélation grossière (z-score)
    method: str = "correlation"   # correlation | beeps
    n_points: int = 0
    residual_ms: float = 0.0
    ok: bool = False
    message: str = ""
    points: list = field(default_factory=list)

    @property
    def drift_ppm(self) -> float:
        return (self.scale - 1.0) * 1e6

    def to_dict(self) -> dict:
        d = asdict(self)
        d["drift_ppm"] = round(self.drift_ppm, 2)
        return d

    def cam_time(self, t_mic: float) -> float:
        return self.offset_s + self.scale * t_mic

    def mic_time(self, t_cam: float) -> float:
        return (t_cam - self.offset_s) / self.scale

    def audio_filter(self, sr: int = 48000) -> str:
        """Filtre ffmpeg qui recale l'audio micro sur le temps de la caméra, à ~0,5 ms près.

        (`atempo` est écarté : il recolle des fenêtres et décale localement de ±10 ms.)
        """
        comp = "aresample={sr}:async=1000:min_comp=0.00002:comp_duration=1".format(sr=sr)
        if abs(self.scale - 1.0) < 1e-9 and abs(self.offset_s) < 1e-9:
            return "anull"
        off = self.offset_s
        chain = []
        if off < 0:   # la caméra a démarré après le micro : on coupe le début du micro
            chain.append(f"atrim=start={-off / self.scale:.6f},asetpts=PTS-STARTPTS")
            off = 0.0
        if abs(self.scale - 1.0) > 1e-9:
            chain.append(f"asetpts='PTS*{self.scale:.9f}'")
            chain.append(comp)
        if off > 0:   # retard exact, en échantillons (pas de rattrapage de l'étirement)
            chain.append(f"adelay={int(round(off * sr))}S:all=1")
        return ",".join(chain) or "anull"


# --------------------------------------------------------------------- outils
def _prep(env: np.ndarray) -> np.ndarray:
    x = np.sqrt(env.astype(np.float64))
    k = 200
    c = np.concatenate([[0.0], np.cumsum(x)])
    half = k // 2
    idx = np.arange(len(x))
    lo, hi = np.clip(idx - half, 0, len(x)), np.clip(idx + half, 0, len(x))
    ma = (c[hi] - c[lo]) / np.maximum(hi - lo, 1)
    x = x - ma
    return x / (x.std() + 1e-12)


def _pow2(n: int) -> int:
    return 1 << (int(n - 1).bit_length())


def coarse_offset(env_cam: np.ndarray, env_ref: np.ndarray) -> tuple[float, float]:
    """Décalage (s) tel que cam(t) ≈ ref(t - offset), et son score de confiance."""
    a, b = _prep(env_cam), _prep(env_ref)
    n = _pow2(len(a) + len(b))
    r = np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)
    lags = np.arange(-(len(b) - 1), len(a))
    vals = np.concatenate([r[n - (len(b) - 1):], r[:len(a)]]) if len(b) > 1 else r[:len(a)]
    overlap = np.minimum(len(a), len(b) + lags) - np.maximum(0, lags)
    valid = overlap >= 0.3 * min(len(a), len(b))
    vals = np.where(valid, vals / np.maximum(overlap, 1), -np.inf)
    k = int(np.argmax(vals))
    peak = vals[k]
    mask = valid & (np.abs(lags - lags[k]) > 200)
    rest = vals[mask]
    z = float((peak - rest.mean()) / (rest.std() + 1e-12)) if rest.size > 10 else 0.0
    return float(lags[k]) * HOP, z


def gcc_phat(cam: np.ndarray, ref: np.ndarray, sr: int, k_max: int) -> tuple[int, float]:
    """Retard (en échantillons, sous-échantillon inclus) de `ref` dans `cam`, ∈ [0, k_max], + qualité."""
    n = _pow2(len(cam) + len(ref))
    G = np.fft.rfft(cam, n) * np.conj(np.fft.rfft(ref, n))
    G /= np.abs(G) + 1e-12
    cc = np.fft.irfft(G, n)[: k_max + 1]
    k = int(np.argmax(cc))
    frac = 0.0
    if 0 < k < len(cc) - 1:
        y0, y1, y2 = cc[k - 1], cc[k], cc[k + 1]
        den = y0 - 2 * y1 + y2
        frac = 0.5 * (y0 - y2) / den if den != 0 else 0.0
    rest = np.delete(cc, np.arange(max(0, k - 8), min(len(cc), k + 9)))
    q = float((cc[k] - rest.mean()) / (rest.std() + 1e-12)) if rest.size > 10 else 0.0
    return k + frac, q


def _fit(points: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Droite tc = offset + scale*tr, avec rejet itératif des points aberrants."""
    pts = np.array(points, dtype=np.float64)
    keep = np.ones(len(pts), dtype=bool)
    off, sc = float(np.median(pts[:, 1] - pts[:, 0])), 1.0
    for _ in range(3):
        if keep.sum() >= 2 and np.ptp(pts[keep, 0]) > 60:
            sc, off = np.polyfit(pts[keep, 0], pts[keep, 1], 1)
        else:
            sc, off = 1.0, float(np.median(pts[keep, 1] - pts[keep, 0]))
        res = pts[:, 1] - (off + sc * pts[:, 0])
        lim = max(0.02, 3 * float(np.median(np.abs(res[keep]))) + 1e-9)
        new = np.abs(res) <= lim
        if new.sum() < min(2, len(pts)) or (new == keep).all():
            break
        keep = new
    res = pts[keep, 1] - (off + sc * pts[keep, 0])
    return float(off), float(sc), float(np.sqrt(np.mean(res ** 2)) * 1000) if res.size else 0.0


# --------------------------------------------------------------------- bips
def detect_beeps(x: np.ndarray, sr: int = SR) -> list[float]:
    """Début (s) de chaque série de 3 bips de 1 kHz (voir audio/beep.py)."""
    fl, hop = int(0.02 * sr), int(0.01 * sr)
    if len(x) < fl * 4:
        return []
    w = np.hanning(fl)
    n_fr = (len(x) - fl) // hop + 1
    frames = np.lib.stride_tricks.as_strided(x, (n_fr, fl), (x.strides[0] * hop, x.strides[0]))
    X = np.abs(np.fft.rfft(frames * w, axis=1)) ** 2
    k0 = int(round(1000 * fl / sr))
    tone = X[:, k0 - 1:k0 + 2].sum(1)
    ratio = tone / (X.sum(1) + 1e-12)
    rms = np.sqrt((frames ** 2).mean(1))
    on = (ratio > 0.6) & (rms > max(4 * np.median(rms), 0.003))
    runs, i = [], 0
    while i < len(on):
        if on[i]:
            j = i
            while j + 1 < len(on) and (on[j + 1] or (j + 2 < len(on) and on[j + 2])):
                j += 1
            runs.append((i * hop / sr, (j * hop + fl) / sr))
            i = j + 1
        else:
            i += 1
    runs = [(a, b) for a, b in runs if 0.09 <= b - a <= 0.25]
    out, i = [], 0
    while i + 2 < len(runs):
        a, b, c = runs[i], runs[i + 1], runs[i + 2]
        if abs((b[0] - a[0]) - 0.30) < 0.06 and abs((c[0] - b[0]) - 0.30) < 0.06:
            out.append(_refine_beep(x, sr, a[0]))
            i += 3
        else:
            i += 1
    return out


def _refine_beep(x: np.ndarray, sr: int, t0: float) -> float:
    """Affine le début de la série de bips (précision < 0,1 ms) par corrélation avec le bip connu."""
    from .audio.beep import make_beep
    tpl = make_beep(sr, 1.0).astype(np.float64)
    i0 = max(0, int(t0 * sr) - int(0.05 * sr))
    seg = x[i0: i0 + len(tpl) + int(0.1 * sr)].astype(np.float64)
    if len(seg) < len(tpl):
        return t0
    c = np.correlate(seg, tpl, mode="valid")
    k = int(np.argmax(c))
    if 0 < k < len(c) - 1:
        y0, y1, y2 = c[k - 1], c[k], c[k + 1]
        den = y0 - 2 * y1 + y2
        k = k + (0.5 * (y0 - y2) / den if den != 0 else 0.0)
    return (i0 + k) / sr


def find_beeps(paths, cancel: threading.Event | None = None) -> list[float]:
    found: list[float] = []
    for t0, x in stream_blocks(paths, SR, 60.0, cancel):
        found += [t0 + t for t in detect_beeps(x, SR)]
    return found


# --------------------------------------------------------------------- principal
def estimate_sync(cam_path: str, ref_paths: list[str], env_cam: np.ndarray, env_ref: np.ndarray,
                  ref_duration: float, cancel: threading.Event | None = None,
                  progress=None, n_windows: int = 5, win_s: float = 20.0) -> SyncResult:
    """cam_path : fichier vidéo (son caméra). ref_paths : WAV micros (mixés en une référence)."""
    res = SyncResult()
    if len(env_cam) < 500 or len(env_ref) < 500:
        res.message = "Fichier trop court pour être synchronisé."
        return res
    off0, z = coarse_offset(env_cam, env_ref)
    res.confidence = round(z, 1)
    res.offset_s = off0
    notes = []
    if z < 6:
        notes.append(f"Corrélation faible (score {z:.1f}) : le son de la caméra ressemble peu aux micros.")

    def windows(model_off: float, model_scale: float, margin: float):
        # fenêtres là où il y a le plus de parole, une par tranche de l'épisode
        L = int(win_s / HOP)
        act = np.convolve(env_ref.astype(np.float64), np.ones(L) / L, mode="valid")
        pts = []
        seg = len(act) / n_windows
        for i in range(n_windows):
            lo, hi = int(i * seg), int((i + 1) * seg)
            if hi - lo < 2:
                continue
            j = lo + int(np.argmax(act[lo:hi]))
            tr0 = j * HOP
            if act[j] < 2e-4:
                continue
            tc0 = model_off + model_scale * tr0 - margin
            if tc0 < 0:
                continue
            ref = decode_pcm(ref_paths, SR, tr0, win_s)
            cam = decode_pcm(cam_path, SR, tc0, win_s + 2 * margin)
            if len(ref) < SR * 5 or len(cam) < len(ref):
                continue
            k, q = gcc_phat(cam, ref, SR, int(2 * margin * SR))
            if q < 6:
                continue
            mid = tr0 + len(ref) / SR / 2
            tc_mid_for_tr0 = tc0 + k / SR      # instant caméra correspondant à tr0
            pts.append((float(tr0), float(tc_mid_for_tr0), float(q)))
            if progress:
                progress(len(pts) / n_windows)
            if cancel is not None and cancel.is_set():
                raise Cancelled()
        return pts

    points = windows(off0, 1.0, 1.5)
    if len(points) >= 1:
        off, sc, rms = _fit([(a, b) for a, b, _ in points])
        # 2e passe, fenêtres resserrées autour du modèle
        pts2 = windows(off, sc, 0.25)
        if len(pts2) >= max(1, len(points) - 1):
            points = pts2
            off, sc, rms = _fit([(a, b) for a, b, _ in points])
        res.offset_s, res.scale, res.residual_ms, res.n_points = off, sc, rms, len(points)
        res.points = [{"t_mic": round(a, 2), "t_cam": round(b, 4), "q": round(q, 1)} for a, b, q in points]
        res.ok = z >= 6 and len(points) >= 2 and rms < 20
        if len(points) < 2:
            notes.append("Une seule fenêtre exploitable : décalage fiable, dérive non mesurée.")
        if rms >= 20:
            notes.append(f"Mesures incohérentes (écart {rms:.0f} ms).")
    else:
        notes.append("Aucune fenêtre fiable trouvée par corrélation.")

    if not res.ok:
        try:
            cb, rb = find_beeps(cam_path, cancel), find_beeps(ref_paths, cancel)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            cb, rb = [], []
            notes.append(f"Recherche des bips impossible ({e}).")
        if cb and rb:
            pts = [(rb[0], cb[0])]
            if len(cb) > 1 and len(rb) > 1:
                pts.append((rb[-1], cb[-1]))
            off, sc, rms = _fit(pts)
            res = SyncResult(offset_s=off, scale=sc, confidence=res.confidence, method="beeps",
                             n_points=len(pts), residual_ms=rms, ok=True, points=[
                                 {"t_mic": round(a, 3), "t_cam": round(b, 4), "q": 99.0} for a, b in pts])
            notes.append("Synchro faite grâce aux bips.")
        else:
            notes.append("Bips introuvables aussi : synchronise à la main (décalage ci-dessous), "
                         "ou refais un clap net devant la caméra.")
    res.message = " ".join(notes)
    return res
