"""Horodatages exacts des images d'une vidéo (sans décoder) : sert à caler les coupes sur les images."""
from __future__ import annotations

import re
import subprocess

import numpy as np

from ..media import MediaError, ffmpeg_exe


def frame_times(path: str) -> np.ndarray:
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0",
                        "-c", "copy", "-f", "framecrc", "-"], capture_output=True, text=True)
    if p.returncode != 0 or "#tb" not in p.stdout:
        raise MediaError("Impossible de lire les images de la vidéo (fichier abîmé ?).")
    tb = re.search(r"#tb 0: (\d+)/(\d+)", p.stdout)
    num, den = int(tb[1]), int(tb[2])
    ts = []
    for line in p.stdout.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 3 and parts[2].lstrip("-").isdigit():
            ts.append(int(parts[2]))
    if len(ts) < 2:
        raise MediaError("La vidéo ne contient pas assez d'images.")
    t = np.sort(np.array(ts, dtype=np.float64)) * num / den
    return t - t[0]
