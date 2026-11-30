"""Habillage de marque : couleurs, police, style de sous-titres, logo. Réglé une fois, réutilisé partout."""
from __future__ import annotations

import copy
import re
import shutil
from pathlib import Path

from .config import home_dir
from .media import MediaError
from .transcript import load_json
from .util import atomic_write_json

DEFAULT_BRAND: dict = {
    "name": "",
    "colors": {"primary": "#C8333F", "text": "#FFFFFF", "accent": "#FFD166", "dark": "#1B1F24"},
    "font": "Roboto",            # nom affiché
    "font_file": "",             # chemin d'une police .ttf/.otf (sinon Roboto Black embarquée)
    "logo": "",                  # PNG transparent (facultatif)
    "logo_position": "top-right",
    "subtitles": {
        "style": "highlight",    # highlight (mot actif en couleur) | box (mot actif encadré) | karaoke | plain
        "max_words": 4,
        "uppercase": False,
        "size_pct": 4.4,         # % de la hauteur de la vidéo
        "position": "lower",     # lower (zone sûre réseaux) | middle | top
        "highlight": "accent",   # accent | primary
        "outline": True,
    },
}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def brand_path() -> Path:
    return home_dir() / "brand.json"


def load_brand() -> dict:
    b = copy.deepcopy(DEFAULT_BRAND)
    saved = load_json(brand_path(), {}) or {}
    for k, v in saved.items():
        if isinstance(v, dict) and isinstance(b.get(k), dict):
            b[k].update(v)
        elif k in b:
            b[k] = v
    return b


def validate(b: dict) -> dict:
    out = copy.deepcopy(DEFAULT_BRAND)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        elif k in out:
            out[k] = v
    for name, c in out["colors"].items():
        if not _HEX.match(str(c)):
            raise MediaError(f"Couleur « {name} » invalide : {c} (attendu : #RRGGBB).")
    st = out["subtitles"]
    if st["style"] not in ("highlight", "box", "karaoke", "plain"):
        raise MediaError("Style de sous-titres inconnu.")
    st["max_words"] = int(min(8, max(1, st["max_words"])))
    st["size_pct"] = float(min(9, max(2, st["size_pct"])))
    if st["position"] not in ("lower", "middle", "top"):
        raise MediaError("Position de sous-titres inconnue.")
    return out


def save_brand(b: dict) -> dict:
    b = validate(b)
    bdir = home_dir() / "brand"
    bdir.mkdir(parents=True, exist_ok=True)
    for key in ("font_file", "logo"):          # on garde une copie : le fichier d'origine peut bouger
        p = b.get(key)
        if p and Path(p).is_file() and Path(p).parent != bdir:
            dst = bdir / (key + Path(p).suffix.lower())
            shutil.copyfile(p, dst)
            b[key] = str(dst)
        elif p and not Path(p).is_file():
            raise MediaError(f"Fichier introuvable : {p}")
    atomic_write_json(brand_path(), b)
    return b


def font_assets(b: dict) -> tuple[Path, str]:
    """(dossier de polices, nom de famille) à donner à libass."""
    if b.get("font_file") and Path(b["font_file"]).is_file():
        f = Path(b["font_file"])
    else:
        import font_roboto
        f = Path(font_roboto.__file__).parent / "files" / "Roboto-Black.ttf"
    family = b.get("font") or "Roboto"
    try:
        from fontTools.ttLib import TTFont
        name = TTFont(str(f))["name"]
        family = name.getDebugName(4) or name.getBestFamilyName() or family
    except Exception:  # noqa: BLE001
        pass
    return f.parent, family
