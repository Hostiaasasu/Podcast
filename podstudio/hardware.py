"""Détection de la machine et choix du profil de performance.

Chaque Mac utilise le moteur le plus rapide qu'il supporte :
- Apple Silicon : MLX (GPU/Neural) pour la transcription, VideoToolbox pour la vidéo (H.264 + HEVC)
- Intel         : faster-whisper (CPU, int8), VideoToolbox H.264 seulement
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
from dataclasses import asdict, dataclass


@dataclass
class Hardware:
    system: str
    arch: str          # arm64 | x86_64
    chip: str
    ram_gb: float
    cores: int
    macos: str


@dataclass
class Profile:
    name: str
    whisper_backend: str   # mlx | faster-whisper
    whisper_model: str
    video_hw_h264: bool
    video_hw_hevc: bool
    parallel_jobs: int
    notes: list[str]


def _sysctl(key: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", key], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def detect() -> Hardware:
    system = platform.system()
    arch = platform.machine().lower().replace("amd64", "x86_64").replace("aarch64", "arm64")
    chip, ram = "", 0.0
    if system == "Darwin":
        chip = _sysctl("machdep.cpu.brand_string")
        mem = _sysctl("hw.memsize")
        ram = int(mem) / 1024**3 if mem.isdigit() else 0.0
    else:
        try:
            with open("/proc/meminfo") as f:
                m = re.search(r"MemTotal:\s+(\d+) kB", f.read())
                ram = int(m.group(1)) / 1024**2 if m else 0.0
        except OSError:
            pass
    return Hardware(system, arch, chip or arch, round(ram, 1), os.cpu_count() or 1, platform.mac_ver()[0])


def choose_profile(hw: Hardware) -> Profile:
    notes: list[str] = []
    if hw.system == "Darwin" and hw.arch == "arm64":
        model = "large-v3-turbo" if hw.ram_gb >= 8 else "small"
        if hw.ram_gb < 16:
            notes.append("8 Go de RAM : les traitements lourds tournent un par un. Ferme Chrome/Slack/Zoom "
                         "pendant la transcription ; si la mémoire sature, l'outil bascule sur un modèle plus petit.")
        return Profile("apple-silicon", "mlx", model, True, True, 2 if hw.ram_gb >= 16 else 1, notes)
    # Intel (ou autre) : CPU uniquement
    strong = hw.cores >= 8 and hw.ram_gb >= 16
    model = "medium" if strong else "small"
    notes.append("Mac Intel : la transcription d'un épisode de 2 h peut prendre 1 à 2 h (tourne en tâche de fond). "
                 "Astuce : transcris sur le Mac le plus rapide, le projet est un simple dossier à copier.")
    return Profile("intel", "faster-whisper", model, hw.system == "Darwin", False, 1, notes)


def describe() -> dict:
    hw = detect()
    return {"hardware": asdict(hw), "profile": asdict(choose_profile(hw))}
