"""Découpage du transcript en phrases (unités de coupe des clips) et repères temporels."""
from __future__ import annotations

import re

END = re.compile(r"[.!?…]+[\"»”)]*$")


def build_sentences(words: list[dict], max_s: float = 22.0, gap: float = 0.9) -> list[dict]:
    """Phrases : fin de phrase (ponctuation), longue pause, changement de locuteur, ou durée excessive.

    Chaque phrase : {i, a, b (indices de mots, b inclus), start, end, spk, text, complete}.
    """
    out: list[dict] = []
    cur: list[int] = []

    def flush():
        if not cur:
            return
        ws = [words[k] for k in cur]
        out.append({"i": len(out), "a": cur[0], "b": cur[-1], "start": ws[0]["start"], "end": ws[-1]["end"],
                    "spk": ws[0].get("spk"), "text": " ".join(w["w"] for w in ws),
                    "complete": bool(END.search(ws[-1]["w"]))})
        cur.clear()

    for k, w in enumerate(words):
        if cur:
            prev = words[cur[-1]]
            if (w["start"] - prev["end"] >= gap or w.get("spk") != prev.get("spk") or w["end"] - words[cur[0]]["start"] > max_s
                    or END.search(prev["w"])):
                flush()
        cur.append(k)
    flush()
    # les fragments d'un seul mot sont rattachés à la phrase suivante (même locuteur, pause courte)
    merged: list[dict] = []
    for s in out:
        if merged and len(merged[-1]["text"].split()) < 2 and merged[-1]["spk"] == s["spk"] \
                and s["start"] - merged[-1]["end"] < 0.6 and not merged[-1]["complete"]:
            p = merged.pop()
            s = dict(s, a=p["a"], start=p["start"], text=p["text"] + " " + s["text"])
        merged.append(s)
    for i, s in enumerate(merged):
        s["i"] = i
    return merged


def mmss(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def bounds_from_sentences(sents: list[dict], words: list[dict], sa: int, sb: int,
                          lead: float = 0.12, tail: float = 0.35) -> tuple[float, float]:
    """Début/fin d'un extrait de la phrase sa à la phrase sb, avec une petite marge sans toucher aux mots voisins."""
    sa, sb = max(0, min(sa, len(sents) - 1)), max(0, min(sb, len(sents) - 1))
    if sb < sa:
        sa, sb = sb, sa
    first, last = sents[sa], sents[sb]
    prev_end = words[first["a"] - 1]["end"] if first["a"] > 0 else 0.0
    next_start = words[last["b"] + 1]["start"] if last["b"] + 1 < len(words) else last["end"] + tail
    a = max(prev_end + 0.05, first["start"] - lead) if first["start"] - prev_end > 0.05 else first["start"]
    b = min(next_start - 0.05, last["end"] + tail) if next_start - last["end"] > 0.05 else last["end"]
    return round(min(a, first["start"]), 3), round(max(b, last["end"]), 3)
