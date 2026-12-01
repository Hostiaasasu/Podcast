"""Pochette carrée (Spotify / Apple) et vignette 16:9 (YouTube), aux couleurs de la marque."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..brand import font_assets


def _hex(c: str, default=(27, 31, 36)):
    try:
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, AttributeError):
        return default


def _font_path(brand: dict) -> Path:
    if brand.get("font_file") and Path(brand["font_file"]).is_file():
        return Path(brand["font_file"])
    d, _ = font_assets(brand)
    return d / "Roboto-Black.ttf"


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


def _fit(draw, text: str, fpath: Path, max_w: int, max_h: int, start: int, lo: int = 28, spacing: float = 1.12):
    size = start
    while size > lo:
        f = ImageFont.truetype(str(fpath), size)
        lines = _wrap(draw, text, f, max_w)
        if len(lines) * size * spacing <= max_h and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, lines, size
        size -= max(2, size // 25)
    f = ImageFont.truetype(str(fpath), lo)
    return f, _wrap(draw, text, f, max_w), lo


def make_card(brand: dict, title: str, show: str, episode: str, size: tuple[int, int], out: Path, max_bytes: int = 0) -> Path:
    W, H = size
    col = brand.get("colors", {})
    dark, prim, acc, txt = _hex(col.get("dark")), _hex(col.get("primary"), (200, 51, 63)), _hex(col.get("accent"), (255, 209, 102)), _hex(col.get("text"), (255, 255, 255))
    img = Image.new("RGB", (W, H), dark)
    d = ImageDraw.Draw(img)
    u = min(W, H)
    # bandeau de couleur + filet d'accent
    if W == H:
        d.rectangle([0, 0, W, int(H * 0.04)], fill=prim)
        d.rectangle([int(W * 0.08), int(H * 0.70), int(W * 0.08) + int(W * 0.12), int(H * 0.70) + int(u * 0.012)], fill=acc)
        box = (int(W * 0.08), int(H * 0.20), int(W * 0.84), int(H * 0.48))
    else:
        d.rectangle([0, 0, int(W * 0.035), H], fill=prim)
        d.rectangle([int(W * 0.07), int(H * 0.72), int(W * 0.07) + int(W * 0.1), int(H * 0.72) + int(u * 0.012)], fill=acc)
        box = (int(W * 0.07), int(H * 0.17), int(W * 0.78), int(H * 0.52))
    fp = _font_path(brand)
    x0, y0, bw, bh = box
    f, lines, fs = _fit(d, title.upper() if W != H else title, fp, bw, bh, int(u * 0.11))
    y = y0
    for l in lines:
        d.text((x0, y), l, font=f, fill=txt)
        y += int(fs * 1.12)
    small = ImageFont.truetype(str(fp), max(22, int(u * 0.045)))
    ep = ImageFont.truetype(str(fp), max(24, int(u * 0.05)))
    ybase = int(H * 0.76) if W == H else int(H * 0.78)
    if episode:
        d.text((x0, ybase), episode.upper(), font=ep, fill=acc)
    if show:
        d.text((x0, ybase + int(u * 0.075)), show, font=small, fill=txt)
    logo = brand.get("logo")
    if logo and Path(logo).is_file():
        try:
            lg = Image.open(logo).convert("RGBA")
            s = int(u * 0.14) / max(lg.size)
            lg = lg.resize((max(1, int(lg.width * s)), max(1, int(lg.height * s))), Image.LANCZOS)
            img.paste(lg, (W - lg.width - int(u * 0.05), int(u * 0.07)), lg)
        except Exception:  # noqa: BLE001 - un logo illisible ne bloque pas la publication
            pass
    out.parent.mkdir(parents=True, exist_ok=True)
    q = 90
    img.save(out, "JPEG", quality=q, optimize=True, subsampling=0)
    while max_bytes and out.stat().st_size > max_bytes and q > 55:
        q -= 8
        img.save(out, "JPEG", quality=q, optimize=True)
    return out
