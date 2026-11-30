"""Accès à ffmpeg : sondage des fichiers, proxies, décodage audio, annulation."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterator

import numpy as np


class MediaError(Exception):
    """Erreur affichable à l'utilisateur (français)."""


class Cancelled(Exception):
    pass


_FF: str | None = None
_ENCODERS: str | None = None


def ffmpeg_exe() -> str:
    """ffmpeg système (Homebrew…) s'il existe, sinon celui embarqué (imageio-ffmpeg)."""
    global _FF
    if _FF:
        return _FF
    cands = [os.environ.get("PODSTUDIO_FFMPEG")]
    for d in ("/opt/homebrew/bin", "/usr/local/bin"):
        cands.append(os.path.join(d, "ffmpeg"))
    cands.append(shutil.which("ffmpeg"))
    try:
        import imageio_ffmpeg
        cands.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # noqa: BLE001
        pass
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            _FF = c
            return c
    raise MediaError("ffmpeg est introuvable. Relance install.sh.")


def encoders() -> str:
    global _ENCODERS
    if _ENCODERS is None:
        _ENCODERS = subprocess.run([ffmpeg_exe(), "-hide_banner", "-encoders"],
                                   capture_output=True, text=True).stdout
    return _ENCODERS


def has_encoder(name: str) -> bool:
    return re.search(rf"\s{re.escape(name)}\s", encoders()) is not None


@dataclass
class MediaInfo:
    path: str
    duration: float = 0.0
    start: float = 0.0
    has_video: bool = False
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    has_audio: bool = False
    acodec: str = ""
    sample_rate: int = 0
    channels: int = 0
    rotation: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def probe(path: str | Path) -> MediaInfo:
    path = Path(path)
    if not path.is_file():
        raise MediaError(f"Fichier introuvable : {path.name}")
    err = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)(?:, start: (-?\d+(?:\.\d+)?))?", err)
    if not m:
        raise MediaError(f"« {path.name} » n'est pas un fichier audio/vidéo lisible (fichier abîmé ou format non pris en charge).")
    info = MediaInfo(str(path), duration=int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), start=float(m[4] or 0.0))
    v = re.search(r"Video: (\w+).*?, (\d{2,5})x(\d{2,5})[ ,\[]", err)
    if v and "attached pic" not in err.split(v.group(0))[0][-200:] + v.group(0):
        info.has_video, info.vcodec, info.width, info.height = True, v[1], int(v[2]), int(v[3])
        f = re.search(r"(\d+(?:\.\d+)?) fps", err) or re.search(r"(\d+(?:\.\d+)?) tbr", err)
        info.fps = float(f[1]) if f else 0.0
        r = re.search(r"rotation of (-?\d+(?:\.\d+)?) degrees", err)
        if r:
            info.rotation = int(float(r[1])) % 360
            if info.rotation in (90, 270):
                info.width, info.height = info.height, info.width
    a = re.search(r"Audio: (\w+)[^\n,]*, (\d+) Hz, ([^,\n]+)", err)
    if a:
        ch = a[3].strip()
        n = {"mono": 1, "stereo": 2}.get(ch)
        if n is None:
            mm = re.match(r"(\d+)(?:\.(\d))?", ch)
            n = (int(mm[1]) + (1 if mm and mm[2] else 0)) if mm else 2
        info.has_audio, info.acodec, info.sample_rate, info.channels = True, a[1], int(a[2]), n
    return info


def quick_hash(path: str | Path) -> str:
    """Empreinte rapide (taille + date + début/fin) : sert de clé de cache."""
    import hashlib
    p = Path(path)
    st = p.stat()
    h = hashlib.sha1(f"{st.st_size}:{int(st.st_mtime)}".encode())
    with open(p, "rb") as f:
        h.update(f.read(1 << 20))
        if st.st_size > 2 << 20:
            f.seek(-(1 << 20), 2)
            h.update(f.read(1 << 20))
    return h.hexdigest()[:16]


def _friendly(tail: str) -> str:
    t = tail.lower()
    if "no space left" in t:
        return "Disque plein pendant le traitement. Libère de la place puis relance : le travail déjà fait est conservé."
    if "permission denied" in t:
        return "Accès refusé à un fichier. Vérifie les autorisations du dossier."
    if "invalid data found" in t or "moov atom not found" in t:
        return "Un fichier vidéo est abîmé ou incomplet (enregistrement interrompu ?)."
    if "no such file" in t:
        return "Un fichier a disparu (disque externe débranché ?)."
    last = [l for l in tail.strip().splitlines() if l.strip()]
    return "ffmpeg a échoué : " + (last[-1] if last else "erreur inconnue")


def run_ffmpeg(args: list[str], duration: float | None = None,
               on_progress: Callable[[float], None] | None = None,
               cancel: threading.Event | None = None) -> None:
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats"] + args
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    tail: deque = deque(maxlen=40)
    threading.Thread(target=lambda: [tail.append(l) for l in proc.stderr], daemon=True).start()
    done = threading.Event()

    def watch():
        while not done.is_set():
            if cancel is not None and cancel.is_set():
                proc.kill()
                return
            done.wait(0.2)
    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in proc.stdout:
            if on_progress and duration and line.startswith("out_time_us="):
                v = line.split("=", 1)[1].strip()
                if v.lstrip("-").isdigit():
                    on_progress(min(1.0, max(0.0, int(v) / 1e6 / duration)))
        proc.wait()
    finally:
        done.set()
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if proc.returncode != 0:
        raise MediaError(_friendly("".join(tail)))


# ------------------------------------------------------------------ audio
def _mix_args(paths: list[str], post: str = "") -> list[str]:
    args: list[str] = []
    for p in paths:
        args += ["-i", str(p)]
    n = len(paths)
    tail = f",{post}" if post else ""
    if n == 1:
        if post:
            return args + ["-filter_complex", f"[0:a:0]pan=mono|c0=c0{tail}[m]", "-map", "[m]"]
        return args + ["-map", "0:a:0", "-ac", "1"]
    w = "+".join(f"{1.0 / n:.6f}*c{i}" for i in range(n))
    ins = "".join(f"[{i}:a:0]" for i in range(n))
    return args + ["-filter_complex", f"{ins}amerge=inputs={n},pan=mono|c0={w}{tail}[m]", "-map", "[m]"]


def decode_pcm(paths: list[str] | str, sr: int, ss: float | None = None, t: float | None = None) -> np.ndarray:
    """Décode (et mixe en mono) vers float32. `ss`/`t` : fenêtre en secondes."""
    paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    seek: list[str] = []
    if ss is not None:
        seek += ["-ss", f"{ss:.3f}"]
    if t is not None:
        seek += ["-t", f"{t:.3f}"]
    if len(paths) == 1:
        cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error"] + seek + ["-i", str(paths[0])] \
            + ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    else:  # fenêtre appliquée après le mixage
        cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error"] + _mix_args(paths) + seek \
            + ["-ar", str(sr), "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise MediaError(_friendly(p.stderr.decode(errors="ignore")))
    return np.frombuffer(p.stdout, dtype=np.float32).copy()


def stream_blocks(paths: list[str] | str, sr: int = 8000, block_s: float = 60.0,
                  cancel: threading.Event | None = None, hp_hz: float = 0.0) -> Iterator[tuple[float, np.ndarray]]:
    """Décode un fichier long par blocs (mémoire constante) : (t0, échantillons float32 mono)."""
    paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    hp = f"highpass=f={hp_hz:.0f}:poles=2" if hp_hz > 0 else ""
    if len(paths) == 1 and not hp:
        cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(paths[0]),
               "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    else:
        cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error"] + _mix_args(paths, hp) \
            + ["-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    nbytes = int(block_s * sr) * 4
    t0 = 0.0
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            buf = proc.stdout.read(nbytes)
            if not buf:
                break
            buf = buf[: len(buf) // 4 * 4]
            yield t0, np.frombuffer(buf, dtype=np.float32)
            t0 += len(buf) / 4 / sr
    finally:
        if proc.poll() is None:
            proc.kill()
        err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
        proc.wait()
    if proc.returncode not in (0, -9, None) and err.strip() and t0 == 0.0:
        raise MediaError(_friendly(err))


def envelope(paths: list[str] | str, hop_s: float = 0.01, sr: int = 8000,
             cancel: threading.Event | None = None,
             on_progress: Callable[[float], None] | None = None, duration: float | None = None,
             hp_hz: float = 120.0) -> np.ndarray:
    """Énergie RMS par pas de `hop_s` (100 Hz) dans la bande de la voix (passe-haut `hp_hz`, pour que
    grondements et ronflements ne faussent pas la détection de qui parle) ; mémoire constante."""
    hop = int(sr * hop_s)
    out: list[np.ndarray] = []
    carry = np.zeros(0, dtype=np.float32)
    for t0, x in stream_blocks(paths, sr, 60.0, cancel, hp_hz):
        x = np.concatenate([carry, x])
        n = len(x) // hop * hop
        carry = x[n:]
        if n:
            out.append(np.sqrt(np.mean(x[:n].reshape(-1, hop).astype(np.float64) ** 2, axis=1)).astype(np.float32))
        if on_progress and duration:
            on_progress(min(1.0, (t0 + len(x) / sr) / duration))
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


# ------------------------------------------------------------------ vidéo
def make_proxy(src: str | Path, dst: str | Path, info: MediaInfo,
               on_progress: Callable[[float], None] | None = None,
               cancel: threading.Event | None = None) -> None:
    """Proxy 540p léger pour la prévisualisation (matériel VideoToolbox si dispo)."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.stem + ".part.mp4")
    pre: list[str] = []
    if sys.platform == "darwin":
        pre = ["-hwaccel", "videotoolbox"]
    if has_encoder("h264_videotoolbox"):
        venc = ["-c:v", "h264_videotoolbox", "-b:v", "2500k", "-allow_sw", "1"]
    else:
        venc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "27"]
    vf = "scale=-2:540:flags=fast_bilinear,format=yuv420p" if info.height > 540 else "format=yuv420p"
    args = pre + ["-i", str(src), "-map", "0:v:0", "-vf", vf] + venc + ["-g", "25"]
    if info.has_audio:
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "96k", "-ac", "2"]
    args += ["-movflags", "+faststart", "-f", "mp4", str(part)]
    try:
        run_ffmpeg(args, info.duration, on_progress, cancel)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, dst)
