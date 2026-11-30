"""Sous-titres ASS aux couleurs de la marque (mot actif en surbrillance), dans la zone sûre des réseaux."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from ..brand import font_assets


def _bgr(hex_color: str, alpha: int = 0) -> str:
    h = hex_color.lstrip("#")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _t(s: float) -> str:
    cs = int(round(max(0.0, s) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _esc(txt: str) -> str:
    return txt.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def group_words(words: list[dict], max_words: int, max_gap: float = 0.55) -> list[list[dict]]:
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w["start"] - cur[-1]["end"] > max_gap
                    or re.search(r"[.!?…]$", cur[-1]["w"])):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def build_ass(words: list[dict], brand: dict, width: int, height: int) -> str:
    st = brand["subtitles"]
    col = brand["colors"]
    hi = col["primary"] if st["highlight"] == "primary" else col["accent"]
    vertical = height > width
    size = max(24, int(height * st["size_pct"] / 100 * (1.0 if vertical else 1.15)))
    outline = max(2, int(size * 0.09)) if st["outline"] else 0
    align, mv = {"lower": (2, 0.20 if vertical else 0.08), "middle": (5, 0.0), "top": (8, 0.18)}[st["position"]]
    fonts_dir, family = font_assets(brand)
    head = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{family},{size},{_bgr(col['text'])},{_bgr(col['text'])},{_bgr(col['dark'])},"
        f"{_bgr(col['dark'], 120)},0,0,0,0,100,100,0,0,1,{outline},0,{align},{int(width * 0.06)},"
        f"{int(width * 0.06)},{int(height * mv)},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    up = (lambda x: x.upper()) if st["uppercase"] else (lambda x: x)
    ev = []
    for g in group_words(words, st["max_words"]):
        toks = [up(_esc(w["w"])) for w in g]
        if st["style"] == "plain":
            ev.append((g[0]["start"], g[-1]["end"] + 0.12, " ".join(toks)))
        elif st["style"] == "karaoke":
            parts = []
            for w, tk in zip(g, toks):
                parts.append(f"{{\\kf{max(1, int(round((w['end'] - w['start']) * 100)))}}}{tk}")
            ev.append((g[0]["start"], g[-1]["end"] + 0.12, " ".join(parts).replace("{\\kf", "{\\kf", 1)))
        else:   # highlight / box : une ligne par mot ; le mot actif en couleur (ou encadré) et légèrement agrandi
            for i, w in enumerate(g):
                end = g[i + 1]["start"] if i + 1 < len(g) else w["end"] + 0.12
                parts = []
                for j, tk in enumerate(toks):
                    if j == i and st["style"] == "box":
                        parts.append(f"{{\\c{_bgr('#FFFFFF')}\\3c{_bgr(col['primary'])}\\bord{max(4, int(size * 0.2))}\\fscx110\\fscy110"
                                     f"\\t(0,90,\\fscx100\\fscy100)}}{tk}{{\\r}}")
                    elif j == i:
                        parts.append(f"{{\\c{_bgr(hi)}\\fscx112\\fscy112\\t(0,90,\\fscx100\\fscy100)}}{tk}{{\\r}}")
                    else:
                        parts.append(tk)
                ev.append((w["start"], max(end, w["start"] + 0.08), " ".join(parts)))
    lines = [f"Dialogue: 0,{_t(a)},{_t(b)},Default,,0,0,0,,{txt}" for a, b, txt in ev]
    if st["style"] == "karaoke":   # karaoké : couleur « chantée » = surbrillance
        head = head.replace(f"{_bgr(col['text'])},{_bgr(col['text'])},{_bgr(col['dark'])}",
                            f"{_bgr(hi)},{_bgr(col['text'])},{_bgr(col['dark'])}", 1)
    return head + "\n".join(lines) + "\n"


def write_subs(words: list[dict], brand: dict, width: int, height: int, workdir: Path, name: str) -> tuple[Path, Path]:
    """Écrit l'.ass et une copie de la police (dossier dédié) : renvoie (ass, dossier_polices)."""
    workdir.mkdir(parents=True, exist_ok=True)
    fonts_src, _ = font_assets(brand)
    from ..brand import brand_path  # noqa: F401
    fdir = workdir / "fonts"
    fdir.mkdir(exist_ok=True)
    src_file = Path(brand["font_file"]) if brand.get("font_file") and Path(brand["font_file"]).is_file() \
        else fonts_src / "Roboto-Black.ttf"
    shutil.copyfile(src_file, fdir / ("brand" + src_file.suffix.lower()))
    ass = workdir / f"{name}.ass"
    ass.write_text(build_ass(words, brand, width, height), encoding="utf-8")
    return ass, fdir
