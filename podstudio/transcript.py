"""Transcript : segments, glossaire (correction partout), remplacement global, export SRT/TXT."""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from pathlib import Path

from .util import atomic_write_json

PUNCT_EDGE = re.compile(r"^([\W_]*)(.*?)([\W_]*)$", re.S)


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm(s: str) -> str:
    return strip_accents(PUNCT_EDGE.match(s).group(2)).lower()


def phon(s: str) -> str:
    """Clé phonétique grossière (français) : « hostia », « Ostiaa », « hostiah » -> « ostia »."""
    s = re.sub(r"[^a-z]", "", strip_accents(s).lower())
    s = s.replace("ph", "f").replace("h", "").replace("y", "i").replace("k", "c").replace("w", "v")
    return re.sub(r"(.)\1+", r"\1", s)


# ------------------------------------------------------------------ glossaire
def parse_glossary(text: str) -> dict:
    """Une ligne par terme : `Hostiaa` ou `Hostiaa = hostia, ostia` (variantes à corriger)."""
    terms = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        term, _, rest = line.partition("=")
        term = term.strip()
        if term:
            terms.append({"term": term, "variants": [v.strip() for v in rest.split(",") if v.strip()]})
    return {"terms": terms}


def glossary_to_text(g: dict) -> str:
    return "\n".join(t["term"] + (" = " + ", ".join(t["variants"]) if t.get("variants") else "")
                     for t in g.get("terms", []))


def prompt_from_glossary(g: dict, limit: int = 220) -> str:
    out = ""
    for t in g.get("terms", []):
        if len(out) + len(t["term"]) + 2 > limit:
            break
        out += (", " if out else "") + t["term"]
    return f"Vocabulaire : {out}." if out else ""


def _split_tokens(words: list[dict], a: int, b: int, tokens: list[str]) -> list[dict]:
    """Remplace words[a:b] par `tokens` en répartissant les horodatages."""
    old = words[a:b]
    lead = PUNCT_EDGE.match(old[0]["w"]).group(1)
    trail = PUNCT_EDGE.match(old[-1]["w"]).group(3)
    toks = list(tokens)
    if toks:
        toks[0] = lead + toks[0]
        toks[-1] = toks[-1] + trail
    start, end = old[0]["start"], old[-1]["end"]
    new = []
    for k, t in enumerate(toks):
        if len(toks) == len(old):
            s, e = old[k]["start"], old[k]["end"]
        else:
            step = (end - start) / len(toks)
            s, e = start + k * step, start + (k + 1) * step
        nw = {kk: vv for kk, vv in old[min(k, len(old) - 1)].items() if kk not in ("w", "start", "end")}
        nw.update(w=t, start=round(s, 3), end=round(e, 3), g=True)
        new.append(nw)
    return words[:a] + new + words[b:]


def apply_glossary(words: list[dict], glossary: dict) -> tuple[list[dict], list[dict]]:
    """Corrige les mots proches (orthographe/phonétique) ou listés comme variantes."""
    pats = []
    for t in glossary.get("terms", []):
        tt = t["term"].split()
        pats.append({"tokens": tt, "n": len(tt), "term": t["term"], "joined": norm("".join(tt)),
                     "phon": phon("".join(tt)), "variants": {" ".join(norm(x) for x in v.split()) for v in t.get("variants", [])}})
    pats.sort(key=lambda p: -p["n"])
    changes, i = [], 0
    while i < len(words):
        hit = None
        for p in pats:
            n = p["n"]
            for L in {n, n + 1, max(1, n - 1)} if n > 1 else {1}:
                if i + L > len(words):
                    continue
                seg = words[i:i + L]
                raw = " ".join(w["w"] for w in seg)
                key = " ".join(norm(w["w"]) for w in seg)
                joined = norm("".join(w["w"] for w in seg))
                core = " ".join(PUNCT_EDGE.match(w["w"]).group(2) for w in seg)
                if core == p["term"]:
                    continue
                ok = key in p["variants"]
                if not ok and len(p["joined"]) >= 5:   # mots courts : variantes explicites seulement
                    ok = joined == p["joined"] or (len(p["phon"]) >= 3 and phon(joined) == p["phon"]) or \
                        (len(joined) >= 6 and difflib.SequenceMatcher(None, joined, p["joined"]).ratio() >= 0.88)
                if ok:
                    hit = (p, L, raw)
                    break
            if hit:
                break
        if hit:
            p, L, raw = hit
            words = _split_tokens(words, i, i + L, p["tokens"])
            changes.append({"at": i, "old": raw, "new": p["term"]})
            i += p["n"]
        else:
            i += 1
    return words, changes


def global_replace(words: list[dict], find: str, replace: str, whole_word: bool = True,
                   case_sensitive: bool = False) -> tuple[list[dict], int]:
    ft = find.split()
    if not ft:
        return words, 0
    cmp = (lambda s: PUNCT_EDGE.match(s).group(2)) if case_sensitive else norm
    target = [cmp(t) for t in ft]
    rt = replace.split()
    count, i = 0, 0
    while i < len(words):
        L = len(ft)
        if i + L <= len(words) and [cmp(w["w"]) for w in words[i:i + L]] == target:
            words = _split_tokens(words, i, i + L, rt) if rt else words[:i] + words[i + L:]
            count += 1
            i += max(len(rt), 1)
        elif not whole_word and L == 1 and target[0] and target[0] in cmp(words[i]["w"]):
            w = words[i]["w"]
            flags = 0 if case_sensitive else re.IGNORECASE
            new = re.sub(re.escape(ft[0]), replace, w, flags=flags)
            if new != w:
                words[i] = dict(words[i], w=new, g=True)
                count += 1
            i += 1
        else:
            i += 1
    return words, count


def replace_range(words: list[dict], a: int, b: int, text: str) -> list[dict]:
    """Remplace les mots a..b (inclus) par `text` (édition d'une ligne)."""
    toks = text.split()
    if not toks:
        return words[:a] + words[b + 1:]
    return _split_tokens(words, a, b + 1, toks)


# ------------------------------------------------------------------ segments / export
def build_segments(words: list[dict], gap: float = 0.8, max_len: float = 15.0) -> list[dict]:
    segs, cur = [], None
    for i, w in enumerate(words):
        brk = cur is None or w.get("spk") != cur["spk"] or w["start"] - words[i - 1]["end"] >= gap \
            or w["end"] - cur["start"] > max_len
        if brk:
            cur = {"a": i, "b": i, "start": w["start"], "end": w["end"], "spk": w.get("spk")}
            segs.append(cur)
        cur["b"], cur["end"] = i, w["end"]
    for s in segs:
        s["text"] = " ".join(w["w"] for w in words[s["a"]: s["b"] + 1])
    return segs


def _ts(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(words: list[dict], max_chars: int = 84, max_dur: float = 6.0, show_speaker: bool = False) -> str:
    cues, cur = [], []
    for i, w in enumerate(words):
        if cur:
            text = " ".join(x["w"] for x in cur)
            if (len(text) + len(w["w"]) + 1 > max_chars or w["end"] - cur[0]["start"] > max_dur
                    or w["start"] - cur[-1]["end"] > 0.8 or w.get("spk") != cur[0].get("spk")):
                cues.append(cur)
                cur = []
            elif re.search(r"[.!?…]$", cur[-1]["w"]) and len(text) > 25:
                cues.append(cur)
                cur = []
        cur.append(w)
    if cur:
        cues.append(cur)
    out = []
    for n, c in enumerate(cues, 1):
        text = " ".join(x["w"] for x in c)
        if len(text) > 42:        # 2 lignes équilibrées
            mid, best = len(text) // 2, 0
            best = min((abs(m.start() - mid), m.start()) for m in re.finditer(" ", text))[1]
            text = text[:best] + "\n" + text[best + 1:]
        if show_speaker and c[0].get("spk"):
            text = f"[{c[0]['spk']}] " + text
        start, end = c[0]["start"], max(c[-1]["end"], c[0]["start"] + 0.8)
        if n < len(cues):
            end = min(end, cues[n][0]["start"] - 0.02) if cues[n][0]["start"] > c[0]["start"] else end
        out.append(f"{n}\n{_ts(start)} --> {_ts(max(end, start + 0.2))}\n{text}\n")
    return "\n".join(out)


def to_txt(words: list[dict]) -> str:
    lines = []
    for s in build_segments(words):
        who = f"{s['spk']} : " if s.get("spk") else ""
        lines.append(f"[{_ts(s['start'])[:8]}] {who}{s['text']}")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ persistance
def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_transcript(tdir: Path, data: dict, keep_prev: bool = True) -> None:
    tdir.mkdir(parents=True, exist_ok=True)
    cur = tdir / "transcript.json"
    if not (tdir / "transcript.orig.json").exists() and not cur.exists():
        atomic_write_json(tdir / "transcript.orig.json", data)
    elif keep_prev and cur.exists():
        atomic_write_json(tdir / "transcript.prev.json", load_json(cur))
    atomic_write_json(cur, data)
