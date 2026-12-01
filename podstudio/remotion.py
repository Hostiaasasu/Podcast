"""Pont vers Remotion (habillage animé) : sous-titres animés, carte de titre, logo, aux couleurs de la marque.

Remotion est gratuit pour un particulier ou une équipe de 3 personnes maximum (au-delà : licence payante).
Il rend image par image dans un navigateur : très beau, mais plus lent que ffmpeg -> réservé aux vidéos courtes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Callable

from .brand import font_assets
from .media import Cancelled, MediaError

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "remotion"


def node_bin() -> str | None:
    for c in (os.environ.get("PODSTUDIO_NODE"), str(ROOT / ".tools" / "node" / "bin" / "node"), shutil.which("node")):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            try:
                v = subprocess.run([c, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
                if int(re.match(r"v(\d+)", v)[1]) >= 18:
                    return c
            except (OSError, subprocess.SubprocessError, TypeError, ValueError):
                continue
    return None


def status() -> dict:
    node = node_bin()
    return {"node": node, "installed": (DIR / "node_modules" / "remotion").is_dir(), "dir": str(DIR),
            "ready": bool(node) and (DIR / "node_modules" / "remotion").is_dir()}


def ensure_ready() -> str:
    st = status()
    if not st["node"]:
        raise MediaError("Node.js (≥ 18) est introuvable : le moteur « Design animé » en a besoin. "
                         "Relance install.sh (il l'installe), ou choisis le moteur « Rapide (ffmpeg) ».")
    if not st["installed"]:
        raise MediaError("Les composants Remotion ne sont pas installés. Relance install.sh, "
                         "ou choisis le moteur « Rapide (ffmpeg) ».")
    return st["node"]


def estimate_seconds(duration_s: float, fps: float) -> int:
    """Estimation prudente : ~10 images/s rendues sur un portable récent."""
    return int(duration_s * fps / 10)


def render_clip(cut_video: Path, words: list[dict], brand: dict, title: dict | None, out: Path, fps: int,
                width: int, height: int, duration_s: float, workdir: Path, crf: int = 16,
                progress: Callable[[float], None] | None = None, cancel: threading.Event | None = None,
                keywords: list[str] | None = None) -> None:
    node = ensure_ready()
    pub = workdir / "remotion-public"
    shutil.rmtree(pub, ignore_errors=True)
    pub.mkdir(parents=True)
    try:
        os.symlink(cut_video, pub / "video.mp4")
    except OSError:
        shutil.copyfile(cut_video, pub / "video.mp4")
    props = {"video": "video.mp4", "fps": fps, "width": width, "height": height,
             "durationInFrames": max(1, int(round(duration_s * fps))), "words": words, "title": title or None,
             "keywords": [k.lower() for k in (keywords or [])],
             "fontFile": None, "logo": None, "logoPosition": brand.get("logo_position", "top-right"),
             "brand": {"colors": brand["colors"], "font": brand.get("font", "Roboto"), "subtitles": brand["subtitles"]}}
    fdir, _ = font_assets(brand)
    ff = Path(brand["font_file"]) if brand.get("font_file") and Path(brand["font_file"]).is_file() else fdir / "Roboto-Black.ttf"
    shutil.copyfile(ff, pub / ("brand-font" + ff.suffix.lower()))
    props["fontFile"] = "brand-font" + ff.suffix.lower()
    if brand.get("logo") and Path(brand["logo"]).is_file():
        shutil.copyfile(brand["logo"], pub / "logo.png")
        props["logo"] = "logo.png"
    pj = workdir / "remotion-props.json"
    pj.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
    part = out.with_name(out.stem + ".part.mp4")
    proc = subprocess.Popen([node, "render.mjs", str(pj), str(part), str(pub), str(crf)], cwd=DIR, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1)
    tail: deque = deque(maxlen=30)
    threading.Thread(target=lambda: [tail.append(l) for l in proc.stderr], daemon=True).start()
    done = threading.Event()

    def watch():
        while not done.is_set():
            if cancel is not None and cancel.is_set():
                proc.kill()
                return
            done.wait(0.3)
    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in proc.stdout:
            if line.startswith("PROGRESS ") and progress:
                progress(min(1.0, float(line.split()[1])))
        proc.wait()
    finally:
        done.set()
    if cancel is not None and cancel.is_set():
        part.unlink(missing_ok=True)
        raise Cancelled()
    if proc.returncode != 0 or not part.exists():
        part.unlink(missing_ok=True)
        err = [l.strip() for l in "".join(tail).strip().splitlines() if l.strip() and not l.strip().startswith("at ")]
        msg = " | ".join(err[-4:]) if err else "erreur inconnue"
        if "browser" in msg.lower() or "chrome" in msg.lower():
            msg += " — le navigateur de Remotion n'est pas disponible (connexion internet au premier lancement)."
        raise MediaError(f"Le rendu Remotion a échoué : {msg}")
    part.replace(out)
