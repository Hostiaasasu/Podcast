"""Réglages utilisateur (dossier de travail, dernier matériel utilisé)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .util import atomic_write_json


def home_dir() -> Path:
    return Path(os.environ.get("PODSTUDIO_HOME", Path.home() / ".podstudio"))


def default_workdir() -> Path:
    return Path.home() / "PodStudio"


def load_config() -> dict:
    path = home_dir() / "config.json"
    cfg = {"workdir": str(default_workdir())}
    try:
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    atomic_write_json(home_dir() / "config.json", cfg)
