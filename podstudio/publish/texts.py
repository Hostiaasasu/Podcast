"""Textes de publication : 3 titres, description, chapitres, notes d'épisode, hashtags, citation.

Claude propose ; `finalize` garantit ce qui peut casser une publication (chapitres YouTube valides, citation
recopiée mot pour mot depuis la transcription, titres < 100 caractères, hashtags propres).
"""
from __future__ import annotations

import json
import re
from collections import Counter

from ..clips import select as SEL
from ..clips.sentences import mmss
from ..media import MediaError

SYSTEM = """Tu es responsable éditorial d'un podcast francophone. Tu reçois la transcription d'un épisode, découpée en \
phrases numérotées [numéro|minute|durée] avec le locuteur. Tu rédiges le pack de publication (Spotify, YouTube, Apple \
Podcasts) en {langue}.

RÈGLES NON NÉGOCIABLES
- Tu n'inventes RIEN : pas de nom d'invité, de marque, de chiffre, de lien, de sponsor ou de promesse qui ne soit \
pas dans la transcription. Si une information manque, tu ne la mets pas.
- Les titres ne trompent pas : ce qu'ils promettent est réellement dit dans l'épisode.

CONTENU
- titles : exactement 3 titres, 3 angles différents (1 = la promesse / le bénéfice ; 2 = la question ou la tension ; \
3 = direct et factuel). 70 caractères maximum, sans guillemets, sans « Épisode N », sans majuscules criardes.
- description : 2 paragraphes (accroche qui donne envie, puis ce qu'on y apprend), 500 à 1000 caractères, sans \
hashtags, sans liste, sans lien.
- chapters : {n_min} à {n_max} chapitres qui suivent le fil de l'épisode (un changement de sujet réel, pas un \
découpage régulier). sentence_id = numéro de la phrase où le sujet commence. Le premier chapitre commence à la phrase 0. \
Titre : 60 caractères maximum, informatif (pas « Partie 2 »), sans numérotation. Deux chapitres sont séparés d'au \
moins 60 secondes.
- show_notes : 5 à 8 points clés, chacun une phrase complète qui dit quelque chose de précis et d'utile.
- hashtags : 5 à 8 mots-clés pertinents, sans le signe # et sans espace.
- quote_sentence_id : le numéro de la phrase la plus citable (autonome, forte, 40 à 200 caractères).

Réponds uniquement avec l'objet JSON demandé."""

SCHEMA = {
    "type": "object",
    "properties": {
        "titles": {"type": "array", "items": {"type": "string"}},
        "description": {"type": "string"},
        "chapters": {"type": "array", "items": {
            "type": "object",
            "properties": {"sentence_id": {"type": "integer"}, "title": {"type": "string"}},
            "required": ["sentence_id", "title"], "additionalProperties": False}},
        "show_notes": {"type": "array", "items": {"type": "string"}},
        "hashtags": {"type": "array", "items": {"type": "string"}},
        "quote_sentence_id": {"type": "integer"},
    },
    "required": ["titles", "description", "chapters", "show_notes", "hashtags", "quote_sentence_id"],
    "additionalProperties": False,
}

MIN_GAP_S = 60.0          # écart minimal entre deux chapitres (YouTube exige ≥ 10 s ; 60 s lit mieux)
YT_TITLE_MAX = 100


def chapter_range(duration: float) -> tuple[int, int]:
    mins = duration / 60
    return (max(3, int(mins // 12)), max(4, min(14, int(mins // 4) + 1)))


def generate(sel: SEL.ClaudeSelector, sents: list[dict], duration: float, language: str, context: str) -> dict:
    text = SEL.format_transcript(sents)
    if SEL.estimate_tokens(text) > 600_000:
        raise MediaError("L'épisode est trop long pour une seule analyse (plus de ~4 h). Découpe-le ou utilise le mode « sans IA ».")
    lo, hi = chapter_range(duration)
    system = SYSTEM.format(langue=language, n_min=lo, n_max=hi)
    user = ((f"Contexte : {context}\n\n" if context else "") + f"Durée de l'épisode : {mmss(duration)}.\n\n"
            + "TRANSCRIPTION :\n" + text)
    resp = sel.request(system, user, schema=SCHEMA, max_tokens=8000)
    if getattr(resp, "stop_reason", None) == "refusal":
        raise MediaError("Claude a refusé d'analyser ce contenu. Essaie un autre modèle ou le mode « sans IA ».")
    if getattr(resp, "stop_reason", None) == "max_tokens":
        raise MediaError("La réponse de Claude a été coupée. Réessaie.")
    body = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    u = getattr(resp, "usage", None)
    usage = {"input_tokens": getattr(u, "input_tokens", 0) or 0, "output_tokens": getattr(u, "output_tokens", 0) or 0,
             "requests": 1, "model": sel.model}
    return {"raw": parse(body), "usage": usage}


def parse(body: str) -> dict:
    body = body.strip()
    m = re.search(r"\{.*\}", body, re.S)
    try:
        d = json.loads(m.group(0) if m else body)
    except ValueError:
        raise MediaError("La réponse de Claude n'est pas lisible. Réessaie (ou change de modèle).") from None
    if not isinstance(d, dict):
        raise MediaError("La réponse de Claude n'est pas lisible. Réessaie.")
    return d


# ------------------------------------------------------------------------------ normalisation
def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    if len(s) <= n:
        return s
    cut = s[:n - 1].rsplit(" ", 1)[0] or s[:n - 1]
    return cut.rstrip(" ,;:-") + "…"


def clean_hashtags(tags, limit: int = 8) -> list[str]:
    out: list[str] = []
    for t in tags or []:
        t = re.sub(r"[^\w]", "", str(t).replace("#", "").replace(" ", ""), flags=re.U)
        if t and t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out[:limit]


def _int(v, default=-1) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def fix_chapters(items: list[dict], sents: list[dict], duration: float) -> list[dict]:
    """Chapitres valides : triés, premier à 0:00, écart ≥ MIN_GAP_S, aucun dans les 30 dernières secondes."""
    ch = []
    for c in items or []:
        i = _int(c.get("sentence_id", c.get("sent")))
        if 0 <= i < len(sents):
            ch.append({"sent": i, "t": round(sents[i]["start"], 2), "title": _clip(c.get("title", ""), 60) or "Suite"})
    ch.sort(key=lambda c: c["t"])
    out: list[dict] = []
    for c in ch:
        if out and c["t"] - out[-1]["t"] < MIN_GAP_S:
            continue
        if c["t"] > duration - min(30.0, duration * 0.1) and out:
            continue
        out.append(c)
    if not out or out[0]["t"] > 5:
        out.insert(0, {"sent": 0, "t": 0.0, "title": "Introduction"})
        if len(out) > 1 and out[1]["t"] - 0 < MIN_GAP_S:
            out.pop(1)
    out[0]["t"], out[0]["sent"] = 0.0, 0
    return out[:15]


def verbatim_quote(sid: int, sents: list[dict]) -> dict:
    """La citation est TOUJOURS le texte exact d'une phrase de la transcription (jamais une reformulation)."""
    if not (0 <= sid < len(sents)) or not (25 <= len(sents[sid]["text"]) <= 260):
        best = [s for s in sents if s["complete"] and 60 <= len(s["text"]) <= 200]
        if not best:
            best = [s for s in sents if 30 <= len(s["text"]) <= 260] or sents
        s = max(best, key=lambda x: (len(x["text"].split()) > 8, len(x["text"]))) if best else sents[0]
    else:
        s = sents[sid]
    return {"sent": s["i"], "text": s["text"].strip(), "spk": s.get("spk"), "t": round(s["start"], 2)}


def finalize(raw: dict, sents: list[dict], duration: float, name: str, engine: str = "claude") -> dict:
    titles, seen = [], set()
    for t in raw.get("titles") or []:
        t = _clip(str(t).strip().strip("«»\"“” "), YT_TITLE_MAX)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            titles.append(t)
    titles = (titles + [name or "Nouvel épisode"] * 3)[:3] if len(titles) < 3 else titles[:3]
    notes = [_clip(x, 300) for x in (raw.get("show_notes") or []) if str(x).strip()][:10]
    return {"titles": titles, "title_idx": 0, "description": str(raw.get("description") or "").strip()[:3500],
            "chapters": fix_chapters(raw.get("chapters"), sents, duration), "show_notes": notes,
            "hashtags": clean_hashtags(raw.get("hashtags")), "quote": verbatim_quote(_int(raw.get("quote_sentence_id")), sents),
            "engine": engine}


# ------------------------------------------------------------------------------ repli sans IA
STOP = set("""le la les un une des de du d l et ou mais donc or ni car que qui quoi dont où ce cet cette ces se sa son ses
ma mon mes ta ton tes notre nos votre vos leur leurs je tu il elle on nous vous ils elles me te lui y en à au aux avec
sans sur sous dans par pour comme plus moins très trop aussi alors ensuite après avant pas ne non oui si bien fait faire
est sont était être a ont avait avoir été va vont aller peut peuvent pouvoir faut falloir veux veut voir dit dire
c j m n s t qu juste vraiment quand cela ça c'est genre truc chose choses gens encore déjà même tout tous toute toutes
là ici puis peu beaucoup autre autres deux trois euh ouais ben bah hein voilà donc""".split())


def _keywords(sents: list[dict], k: int = 3) -> list[str]:
    cnt: Counter = Counter()
    for s in sents:
        for w in re.findall(r"[\wÀ-ÿ'’-]+", s["text"].lower()):
            w = w.strip("'’-")
            if len(w) >= 5 and w not in STOP:
                cnt[w] += 1
    return [w for w, c in cnt.most_common(k) if c >= 2] or [w for w, _ in cnt.most_common(k)]


def heuristic(sents: list[dict], duration: float, name: str) -> dict:
    lo, hi = chapter_range(duration)
    n = max(lo, min(hi, int(duration // 420) + 1))
    # coupures : les plus longues pauses autour des frontières régulières
    cuts = [0]
    for k in range(1, n):
        target = duration * k / n
        win = [s for s in sents if abs(s["start"] - target) <= duration / (3 * n) and s["i"] > cuts[-1]]
        if win:
            prev_end = {s["i"]: (sents[s["i"] - 1]["end"] if s["i"] else 0.0) for s in win}
            best = max(win, key=lambda s: s["start"] - prev_end[s["i"]])
            cuts.append(best["i"])
    bounds = cuts + [len(sents)]
    chapters = []
    for a, b in zip(bounds, bounds[1:]):
        kw = _keywords(sents[a:b], 3)
        chapters.append({"sentence_id": a, "title": (" · ".join(kw).capitalize() if kw else "Suite")})
    first = " ".join(s["text"] for s in sents[:6])
    desc = _clip(first, 420)
    kws = _keywords(sents, 8)
    notes = [_clip(s["text"], 240) for s in sorted((s for s in sents if s["complete"] and 70 <= len(s["text"]) <= 220),
                                                   key=lambda s: -len(s["text"]))[:5]]
    notes = [n_ for n_ in dict.fromkeys(notes)]
    raw = {"titles": [name or "Nouvel épisode", f"{name} : {kws[0]}" if kws and name else (kws[0] if kws else "Nouvel épisode"),
                      f"{name} — {' et '.join(kws[:2])}" if len(kws) > 1 and name else (name or "Nouvel épisode")],
           "description": desc, "chapters": chapters, "show_notes": notes, "hashtags": kws[:6], "quote_sentence_id": -1}
    return finalize(raw, sents, duration, name, engine="heuristique")
