"""Suivi du visage (OpenCV, détecteur embarqué) -> trajectoire de cadrage lissée et simplifiée."""
from __future__ import annotations

import subprocess
import threading

import numpy as np

from .. import media as M
from ..media import Cancelled, MediaError


def sample_faces(path: str, duration: float, fps: float = 2.0, cancel: threading.Event | None = None,
                 progress=None) -> np.ndarray:
    """Tableau (n, 4) : t, cx, cy, hauteur du visage (0..1, relatifs à l'image) ; NaN si aucun visage."""
    try:
        import cv2
    except ImportError as e:
        raise MediaError(f"OpenCV n'est pas installé ({e}). Relance install.sh.")
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if det.empty():
        raise MediaError("Détecteur de visages introuvable dans OpenCV.")
    info = M.probe(path)
    w = 480
    h = int(round(info.height * w / max(info.width, 1) / 2)) * 2
    cmd = [M.ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-an",
           "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    rows, n = [], 0
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            buf = proc.stdout.read(w * h)
            if len(buf) < w * h:
                break
            img = np.frombuffer(buf, np.uint8).reshape(h, w)
            faces = det.detectMultiScale(img, scaleFactor=1.1, minNeighbors=5, minSize=(36, 36))
            t = n / fps
            if len(faces):
                x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                rows.append((t, (x + fw / 2) / w, (y + fh / 2) / h, fh / h))
            else:
                rows.append((t, np.nan, np.nan, np.nan))
            n += 1
            if progress and duration:
                progress(min(1.0, t / duration))
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    if not rows:
        raise MediaError("Aucune image lue pour détecter le visage.")
    return np.array(rows, dtype=np.float64)


def smooth_path(samples: np.ndarray, deadband: float = 0.012, max_speed: float = 0.20) -> dict:
    """Trajectoire douce : on ne bouge pas pour de petits écarts, et lentement quand il le faut.

    Renvoie {"t","cx","cy"} (0..1) à la cadence des échantillons. Sans aucun visage : centre.
    """
    t = samples[:, 0]
    cx, cy = samples[:, 1].copy(), samples[:, 2].copy()
    ok = ~np.isnan(cx)
    if ok.sum() == 0:
        return {"t": t, "cx": np.full(len(t), 0.5), "cy": np.full(len(t), 0.42), "found": 0.0}
    cx = np.interp(t, t[ok], cx[ok])           # comble les trous (visage non détecté)
    cy = np.interp(t, t[ok], cy[ok])
    k = 5                                       # médiane glissante : ignore les fausses détections isolées
    pad = k // 2
    for arr in (cx, cy):
        p = np.pad(arr, pad, mode="edge")
        arr[:] = np.median(np.lib.stride_tricks.sliding_window_view(p, k), axis=1)
    dt = float(np.median(np.diff(t))) if len(t) > 1 else 0.5
    ox, oy = np.empty_like(cx), np.empty_like(cy)
    px, py = cx[0], cy[0]
    for i in range(len(t)):
        dx = cx[i] - px
        if abs(dx) > deadband:
            px += np.sign(dx) * min(abs(dx) - deadband * 0.5, max_speed * dt)
        dy = cy[i] - py
        if abs(dy) > deadband:
            py += np.sign(dy) * min(abs(dy) - deadband * 0.5, max_speed * dt)
        ox[i], oy[i] = px, py
    return {"t": t, "cx": ox, "cy": oy, "found": float(ok.mean())}


def rdp(t: np.ndarray, ys: list[np.ndarray], tol: float) -> list[int]:
    """Simplifie une courbe (Ramer-Douglas-Peucker) : indices des points à garder."""
    keep = {0, len(t) - 1}
    stack = [(0, len(t) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        err = np.zeros(b - a - 1)
        for y in ys:
            line = y[a] + (y[b] - y[a]) * (t[a + 1:b] - t[a]) / max(t[b] - t[a], 1e-9)
            err = np.maximum(err, np.abs(y[a + 1:b] - line))
        i = int(np.argmax(err))
        if err[i] > tol:
            m = a + 1 + i
            keep.add(m)
            stack += [(a, m), (m, b)]
    return sorted(keep)


def sample_all_faces(path: str, duration: float, fps: float = 0.5, cancel: threading.Event | None = None) -> list[list[tuple[float, float, float]]]:
    """Pour chaque image échantillonnée : tous les visages (cx, cy, hauteur), coordonnées 0..1."""
    import cv2
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    info = M.probe(path)
    w = 640
    h = int(round(info.height * w / max(info.width, 1) / 2)) * 2
    cmd = [M.ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-an",
           "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out = []
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            buf = proc.stdout.read(w * h)
            if len(buf) < w * h:
                break
            img = np.frombuffer(buf, np.uint8).reshape(h, w)
            fs = det.detectMultiScale(img, scaleFactor=1.1, minNeighbors=5, minSize=(36, 36))
            out.append([((x + fw / 2) / w, (y + fh / 2) / h, fh / h) for x, y, fw, fh in fs])
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    return out


def cluster_positions(frames: list[list[tuple[float, float, float]]], k: int) -> list[tuple[float, float]]:
    """k positions de visages, de gauche à droite (k-means 1D sur l'abscisse). Liste vide si pas assez de visages."""
    pts = np.array([(x, y) for fr in frames for x, y, _ in fr])
    if len(pts) < 3 * k:
        return []
    xs = np.sort(pts[:, 0])
    cen = np.quantile(xs, (np.arange(k) + 0.5) / k)
    for _ in range(25):
        lab = np.argmin(np.abs(pts[:, 0][:, None] - cen[None, :]), axis=1)
        new = np.array([pts[lab == j, 0].mean() if (lab == j).any() else cen[j] for j in range(k)])
        if np.allclose(new, cen, atol=1e-4):
            break
        cen = new
    lab = np.argmin(np.abs(pts[:, 0][:, None] - cen[None, :], ), axis=1)
    return [(float(cen[j]), float(np.median(pts[lab == j, 1]))) for j in np.argsort(cen) if (lab == j).sum() >= 3]
