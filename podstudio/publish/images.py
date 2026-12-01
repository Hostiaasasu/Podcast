"""Pochette carrée (Spotify / Apple) et vignette 16:9 (YouTube), selon la charte Hosticast V2.

Règles de la charte appliquées : photo d'abord (fond photo assombri si fournie, sinon Nuit), texte blanc, UN seul accent
(Corail), logo petit en haut à gauche, Archivo ExtraBold pour le titre, Instrument Serif italique pour la signature.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from ..brand import asset_font, font_file


def _hex(c: str, default=(23, 16, 46)):
    try:
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, AttributeError):
        return default


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _fit(draw, text: str, fpath: Path, max_w: int, max_h: int, start: int, lo: int = 28, spacing: float = 1.08):
    size = start
    while size > lo:
        f = ImageFont.truetype(str(fpath), size)
        lines = _wrap(draw, text, f, max_w)
        if len(lines) * size * spacing <= max_h and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, lines, size
        size -= max(2, size // 25)
    f = ImageFont.truetype(str(fpath), lo)
    return f, _wrap(draw, text, f, max_w), lo


def _background(brand: dict, size: tuple[int, int], dark: tuple) -> Image.Image:
    W, H = size
    photo = brand.get("cover_photo")
    if photo and Path(photo).is_file():
        try:
            img = ImageOps.fit(Image.open(photo).convert("RGB"), size, Image.LANCZOS)
            veil = Image.new("RGB", size, dark)
            mask = Image.linear_gradient("L").resize(size)          # noir -> blanc de haut en bas : voile plus fort en bas
            mask = mask.point(lambda v: int(120 + v * 0.45))         # 47 % en haut, 65 % en bas : le titre reste lisible
            return Image.composite(veil, img, mask)
        except Exception:  # noqa: BLE001 - une photo illisible ne bloque pas la publication
            pass
    return Image.new("RGB", size, dark)


def make_card(brand: dict, title: str, show: str, episode: str, size: tuple[int, int], out: Path, max_bytes: int = 0) -> Path:
    W, H = size
    col = brand.get("colors", {})
    dark, acc, txt = _hex(col.get("dark")), _hex(col.get("primary"), (255, 79, 110)), _hex(col.get("text"), (255, 255, 255))
    img = _background(brand, size, dark)
    d = ImageDraw.Draw(img)
    u = min(W, H)
    m = int(u * 0.07)                                   # marge
    title_font = font_file(brand)
    # titre (bas gauche, grand, blanc) + filet d'accent unique
    bw, bh = int(W * (0.86 if W == H else 0.74)), int(H * (0.42 if W == H else 0.46))
    f, lines, fs = _fit(d, title, title_font, bw, bh, int(u * 0.115))
    ty = int(H * (0.30 if W == H else 0.26))
    d.rectangle([m, ty - int(u * 0.045), m + int(u * 0.1), ty - int(u * 0.045) + max(6, int(u * 0.011))], fill=acc)
    y = ty
    for l in lines:
        d.text((m, y), l, font=f, fill=txt)
        y += int(fs * 1.08)
    # numéro d'épisode : Archivo Expanded Black, Corail
    base = int(H * 0.80) if W == H else int(H * 0.78)
    ep_f = ImageFont.truetype(str(asset_font("Archivo-ExpandedBlack")), max(22, int(u * 0.042)))
    if episode:
        d.text((m, base), episode.upper(), font=ep_f, fill=acc)
    # signature : nom en gras blanc + « by … » en Instrument Serif italique Corail
    name_f = ImageFont.truetype(str(asset_font("Archivo-ExtraBold")), max(26, int(u * 0.07)))
    sig_f = ImageFont.truetype(str(asset_font("InstrumentSerif-Italic")), max(26, int(u * 0.065)))
    sy = base + int(u * 0.07)
    label = (show or brand.get("name") or "").strip()
    if label:
        d.text((m, sy), label, font=name_f, fill=txt)
        by = (brand.get("byline") or "").strip()
        if by:
            d.text((m + d.textlength(label, font=name_f) + int(u * 0.02), sy + int(u * 0.008)), by, font=sig_f, fill=acc)
    # logo : petit, en haut à gauche (charte : « logo petit, même place »)
    logo = brand.get("logo")
    if logo and Path(logo).is_file():
        try:
            lg = Image.open(logo).convert("RGBA")
            s = int(u * 0.09) / max(lg.size)
            lg = lg.resize((max(1, int(lg.width * s)), max(1, int(lg.height * s))), Image.LANCZOS)
            img.paste(lg, (m, m), lg)
        except Exception:  # noqa: BLE001
            pass
    out.parent.mkdir(parents=True, exist_ok=True)
    q = 90
    img.save(out, "JPEG", quality=q, optimize=True, subsampling=0)
    while max_bytes and out.stat().st_size > max_bytes and q > 55:
        q -= 8
        img.save(out, "JPEG", quality=q, optimize=True)
    return out
