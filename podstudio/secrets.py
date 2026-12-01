"""Clé API Claude : variable d'environnement, sinon fichier privé (0600) dans le dossier de réglages. Jamais dans le code."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .config import home_dir
from .util import atomic_write_json


def _file() -> Path:
    return home_dir() / "secrets.json"


def get_api_key() -> tuple[str | None, str | None]:
    """(clé, origine) — origine : « env » ou « fichier »."""
    k = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if k:
        return k, "env"
    try:
        k = json.loads(_file().read_text(encoding="utf-8")).get("anthropic_api_key", "").strip()
    except (OSError, ValueError):
        k = ""
    return (k, "fichier") if k else (None, None)


def set_api_key(key: str) -> None:
    key = key.strip()
    if not key.startswith("sk-ant-") or len(key) < 20:
        raise ValueError("Cette clé n'a pas le bon format (elle commence par « sk-ant- »).")
    f = _file()
    data = {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    data["anthropic_api_key"] = key
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(f, data)
    os.chmod(f, 0o600)


def clear_api_key() -> None:
    f = _file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        data.pop("anthropic_api_key", None)
        atomic_write_json(f, data)
        os.chmod(f, 0o600)
    except (OSError, ValueError):
        pass


def mask(key: str | None) -> str:
    return "" if not key else key[:7] + "…" + key[-4:]
