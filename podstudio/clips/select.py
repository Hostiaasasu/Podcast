"""Choix des moments forts : Claude (API) ou repli heuristique local, puis normalisation déterministe.

Quoi que réponde le modèle, `finalize` garantit : extraits de min_s à max_s, qui commencent au début d'une phrase et
finissent à la fin d'une phrase, sans chevauchement, au plus n extraits, scores bornés.
"""
from __future__ import annotations

import json
import re

import numpy as np

from ..media import MediaError
from .sentences import bounds_from_sentences, mmss

MODELS = {
    "claude-opus-5-5": "Claude Opus 5.5 (recommandé, le plus fin)",
    "claude-sonnet-5-5": "Claude Sonnet 5.5 (plus économique)",
    "claude-haiku-5-5": "Claude Haiku 5.5 (le moins cher, moins nuancé)",
}
DEFAULT_MODEL = "claude-opus-5-5"
CATEGORIES = ["hook", "punchline", "conseil", "histoire", "chiffre", "controverse", "autre"]

SYSTEM = """Tu es monteur de contenus courts pour les réseaux sociaux (TikTok, Reels, Shorts, LinkedIn). Tu reçois la \
transcription d'un épisode de podcast, découpée en phrases numérotées avec leur horodatage et le locuteur. Tu choisis \
les moments qui donneront les meilleurs clips verticaux.

Un bon clip :
- dure entre {min_s} et {max_s} secondes (additionne les durées des phrases) ;
- COMMENCE sur une phrase qui accroche tout de suite (une affirmation forte, une question, un chiffre, une promesse, \
une opinion tranchée) et jamais sur une suite de phrase (pas de « et », « donc », « du coup », « mais », « alors », \
« parce que » en ouverture, pas de pronom sans référent) ;
- FINIT sur une phrase complète qui conclut : une chute (punchline), un conseil clair ou une résolution ;
- se comprend SANS le reste de l'épisode (aucune référence à « ce dont on parlait avant ») ;
- apporte quelque chose : un conseil actionnable, un chiffre surprenant, une histoire courte avec une chute, une \
opinion qui fait réagir, une erreur à éviter ;
- ne chevauche aucun autre clip choisi.

Variété : mélange les catégories, évite plusieurs clips sur le même sujet. Le score (0 à 100) estime le potentiel \
d'attention et de partage ; sois exigeant : peu de clips au-dessus de 85. La raison explique en une ou deux phrases \
POURQUOI ce clip fonctionne. Le titre est une accroche courte (≤ 60 caractères) en {langue}, sans guillemets. \
« hook » recopie fidèlement la première phrase. « keywords » : 1 à 3 mots clés de l'extrait à mettre en valeur dans \
les sous-titres (mots exacts, tels qu'ils apparaissent).

Réponds uniquement avec l'objet JSON demandé. start_id et end_id sont les numéros des phrases (inclus)."""

SCHEMA = {
    "type": "object",
    "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "start_id": {"type": "integer"}, "end_id": {"type": "integer"},
            "title": {"type": "string"}, "hook": {"type": "string"},
            "category": {"type": "string", "enum": CATEGORIES},
            "score": {"type": "integer"}, "reason": {"type": "string"},
            "keywords": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["start_id", "end_id", "title", "hook", "category", "score", "reason", "keywords"],
        "additionalProperties": False}}},
    "required": ["clips"], "additionalProperties": False,
}


def format_transcript(sents: list[dict]) -> str:
    return "\n".join(f"[{s['i']}|{mmss(s['start'])}|{s['end'] - s['start']:.0f}s] {s.get('spk') or '?'} : {s['text']}" for s in sents)


def estimate_tokens(text: str) -> int:
    return int(len(text) / 3.2)


# ----------------------------------------------------------------------------- appel à Claude
def _explain(e: Exception) -> str:
    import anthropic
    if isinstance(e, anthropic.AuthenticationError):
        return "La clé API Claude est refusée. Vérifie-la dans « Réglages Claude » (elle commence par sk-ant-)."
    if isinstance(e, anthropic.PermissionDeniedError):
        return "Cette clé API n'a pas le droit d'utiliser ce modèle. Choisis un autre modèle ou vérifie ton compte Anthropic."
    if isinstance(e, anthropic.NotFoundError):
        return "Modèle introuvable côté Anthropic. Choisis un autre modèle dans « Réglages Claude »."
    if isinstance(e, anthropic.RateLimitError):
        wait = e.response.headers.get("retry-after") if getattr(e, "response", None) is not None else None
        return "Trop de requêtes en ce moment (limite de ton compte Anthropic)" + (f" : réessaie dans {wait} s." if wait else " : réessaie dans une minute.")
    if isinstance(e, anthropic.APITimeoutError):
        return "L'API Claude met trop de temps à répondre. Réessaie dans un instant."
    if isinstance(e, anthropic.APIConnectionError):
        return "Impossible de joindre l'API Claude. Vérifie ta connexion internet (ou utilise le mode « sans IA »)."
    if isinstance(e, anthropic.BadRequestError):
        msg = getattr(e, "message", str(e))
        if "credit" in msg.lower() or "balance" in msg.lower():
            return "Ton compte Anthropic n'a plus de crédit. Ajoute du crédit sur console.anthropic.com."
        return f"L'API Claude a refusé la demande : {msg}"
    if isinstance(e, anthropic.APIStatusError):
        return f"Erreur de l'API Claude ({e.status_code}) : réessaie dans un instant."
    return f"Erreur inattendue avec l'API Claude : {e}"


class ClaudeSelector:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, base_url: str | None = None, http_client=None,
                 max_retries: int = 2):
        import anthropic
        self.model = model
        kw = {"api_key": api_key, "max_retries": max_retries, "timeout": 300.0}
        if base_url:
            kw["base_url"] = base_url
        if http_client is not None:
            kw["http_client"] = http_client
        self.client = anthropic.Anthropic(**kw)

    def _call(self, system: str, user: str, use_fallbacks: bool = True, use_schema: bool = True, schema: dict | None = None,
              max_tokens: int = 16000):
        kw: dict = {"model": self.model, "max_tokens": max_tokens, "system": system,
                    "messages": [{"role": "user", "content": user}]}
        out_cfg: dict = {}
        if self.model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
            out_cfg["effort"] = "high"
        if use_schema:
            out_cfg["format"] = {"type": "json_schema", "schema": schema or SCHEMA}
        if out_cfg:
            kw["output_config"] = out_cfg
        if use_fallbacks and self.model == "claude-opus-5-5":
            # repli côté serveur si une requête est refusée par les filtres de sécurité (recommandé par Anthropic)
            return self.client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
        return self.client.messages.create(**kw)

    def request(self, system: str, user: str, schema: dict | None = None, max_tokens: int = 16000):
        import anthropic
        attempts = [(True, True), (False, True), (False, False)]
        last: Exception | None = None
        for use_fb, use_schema in attempts:
            try:
                return self._call(system, user, use_fb, use_schema, schema, max_tokens)
            except anthropic.BadRequestError as e:
                msg = str(getattr(e, "message", e)).lower()
                # une option récente refusée : on retente sans elle (la normalisation locale garantit le résultat)
                if use_fb and ("fallback" in msg or "beta" in msg or "server-side" in msg):
                    last = e
                    continue
                if use_schema and ("output_config" in msg or "format" in msg or "schema" in msg or "effort" in msg):
                    last = e
                    continue
                raise MediaError(_explain(e))
            except anthropic.APIError as e:
                raise MediaError(_explain(e))
        raise MediaError(_explain(last) if last else "Appel Claude impossible.")

    def select(self, sents: list[dict], n: int, min_s: float, max_s: float, language: str = "français",
               context: str = "") -> dict:
        text = format_transcript(sents)
        windows = [sents]
        if estimate_tokens(text) > 400_000:        # très long épisode : fenêtres avec recouvrement
            size = max(200, len(sents) // (estimate_tokens(text) // 300_000 + 1))
            windows = [sents[i:i + size + 40] for i in range(0, len(sents), size)]
        system = SYSTEM.format(min_s=int(min_s), max_s=int(max_s), langue=language)
        raw: list[dict] = []
        usage = {"input_tokens": 0, "output_tokens": 0, "requests": 0}
        for w in windows:
            per = max(3, int(round(n * len(w) / len(sents)))) if len(windows) > 1 else n
            user = ((f"Contexte : {context}\n\n" if context else "")
                    + f"Choisis les {per} meilleurs moments (au maximum {per + 4}), classés du meilleur au moins bon.\n\n"
                    + "TRANSCRIPTION (format [numéro|minute|durée] locuteur : texte) :\n" + format_transcript(w))
            resp = self.request(system, user)
            if getattr(resp, "stop_reason", None) == "refusal":
                raise MediaError("Claude a refusé d'analyser ce contenu. Essaie un autre modèle ou le mode « sans IA ».")
            if getattr(resp, "stop_reason", None) == "max_tokens":
                raise MediaError("La réponse de Claude a été coupée. Réduis le nombre de clips demandés.")
            body = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            raw += parse_clips(body)
            u = getattr(resp, "usage", None)
            if u is not None:
                usage["input_tokens"] += getattr(u, "input_tokens", 0) or 0
                usage["output_tokens"] += getattr(u, "output_tokens", 0) or 0
            usage["requests"] += 1
        return {"raw": raw, "usage": usage, "model": self.model}


def parse_clips(body: str) -> list[dict]:
    try:
        data = json.loads(body)
    except ValueError:
        m = re.search(r"\{.*\}", body, re.S)
        if not m:
            raise MediaError("La réponse de Claude n'est pas exploitable (pas de JSON). Réessaie.")
        try:
            data = json.loads(m.group(0))
        except ValueError:
            raise MediaError("La réponse de Claude n'est pas exploitable (JSON invalide). Réessaie.")
    clips = data.get("clips") if isinstance(data, dict) else data
    if not isinstance(clips, list):
        raise MediaError("La réponse de Claude ne contient pas de liste de clips. Réessaie.")
    return [c for c in clips if isinstance(c, dict)]


# ----------------------------------------------------------------------------- normalisation
def _fit(sents: list[dict], words: list[dict], sa: int, sb: int, min_s: float, max_s: float) -> tuple[int, int] | None:
    """Ajuste (sa, sb) pour tenir dans [min_s, max_s] en restant sur des frontières de phrases."""
    n = len(sents)
    sa, sb = max(0, min(sa, n - 1)), max(0, min(sb, n - 1))
    if sb < sa:
        sa, sb = sb, sa
    dur = lambda x, y: bounds_from_sentences(sents, words, x, y)[1] - bounds_from_sentences(sents, words, x, y)[0]
    while dur(sa, sb) < min_s:
        if sb + 1 < n and (sents[sb + 1]["start"] - sents[sb]["end"] < 3.0):
            sb += 1
        elif sa > 0 and (sents[sa]["start"] - sents[sa - 1]["end"] < 3.0):
            sa -= 1
        else:
            return None
    while dur(sa, sb) > max_s:
        if sb > sa:
            sb -= 1                       # on raccourcit par la fin, jamais en coupant une phrase
        else:
            return None
    if dur(sa, sb) < min_s:
        return None
    return sa, sb


def finalize(raw: list[dict], sents: list[dict], words: list[dict], n: int, min_s: float, max_s: float,
             engine: str = "claude") -> list[dict]:
    out: list[dict] = []
    for r in raw:
        try:
            sa, sb = int(r["start_id"]), int(r["end_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if not sents or sa >= len(sents) + 5 or sb < -5:
            continue
        fit = _fit(sents, words, sa, sb, min_s, max_s)
        if fit is None:
            continue
        sa, sb = fit
        a, b = bounds_from_sentences(sents, words, sa, sb)
        try:
            score = int(min(100, max(0, round(float(r.get("score", 50))))))
        except (TypeError, ValueError):
            score = 50
        first = sents[sa]["text"]
        title = str(r.get("title") or "").strip().strip('"«»')[:80] or (first[:57] + "…" if len(first) > 60 else first)
        kw = [str(k).strip() for k in (r.get("keywords") or []) if str(k).strip()][:3]
        out.append({"sa": sa, "sb": sb, "a": a, "b": b, "dur": round(b - a, 1), "title": title,
                    "hook": str(r.get("hook") or first)[:200], "category": r.get("category") if r.get("category") in CATEGORIES else "autre",
                    "score": score, "reason": str(r.get("reason") or "")[:400], "keywords": kw,
                    "speaker": sents[sa].get("spk"), "engine": engine})
    out.sort(key=lambda c: -c["score"])
    kept: list[dict] = []
    for c in out:                                 # pas de chevauchement (> 25 % de la durée du plus court)
        if all(min(c["b"], k["b"]) - max(c["a"], k["a"]) < 0.25 * min(c["dur"], k["dur"]) for k in kept):
            kept.append(c)
        if len(kept) >= n:
            break
    for i, c in enumerate(kept, 1):
        c["id"] = f"c{i:02d}"
        c["status"] = "pending"
    return kept


# ----------------------------------------------------------------------------- repli sans IA
_HOOK = re.compile(r"\b(secret|erreur|personne|jamais|toujours|vérité|vrai|faux|pourquoi|comment|combien|astuce|conseil|"
                   r"règle|piège|danger|gratuit|millions?|milliards?|%|euros?|€)\b", re.I)
_ADVICE = re.compile(r"\b(il faut|vous devez|tu dois|je recommande|conseil|astuce|la clé|le meilleur|évite|n'oublie|"
                     r"commence par|arrête|ne fais pas|retiens|à retenir)\b", re.I)
_BAD_START = re.compile(r"^(et|mais|donc|du coup|alors|parce que|puis|ou|ben|bah|euh|sinon)\b", re.I)
_END = re.compile(r"[.!?…]$")


def heuristic_candidates(sents: list[dict], words: list[dict], n: int, min_s: float, max_s: float,
                         energy: np.ndarray | None = None) -> list[dict]:
    """Choix sans IA : accroche en début, chute en fin, débit et volume vivants. Moins fin que Claude (à relire)."""
    cands = []
    p90 = float(np.percentile(energy, 90)) if energy is not None and len(energy) else 0.0
    for i, s in enumerate(sents):
        t = s["text"]
        if _BAD_START.match(t) or len(t.split()) < 4:
            continue
        j, dur = i, s["end"] - s["start"]
        while j + 1 < len(sents) and dur < min_s and sents[j + 1]["start"] - sents[j]["end"] < 2.5:
            j += 1
            dur = sents[j]["end"] - s["start"]
        if dur < min_s or dur > max_s:
            continue
        last = sents[j]
        text = " ".join(x["text"] for x in sents[i:j + 1])
        wps = len(text.split()) / max(dur, 1e-6)
        score = 35.0
        score += 18 if "?" in t[:120] else 0
        score += 14 if _HOOK.search(t) else 0
        score += 12 if re.search(r"\d", t) else 0
        score += 14 if _ADVICE.search(text) else 0
        score += 8 if _END.search(last["text"]) else -10
        score += 6 if 2.2 <= wps <= 3.6 else 0
        if energy is not None and p90 > 0:
            a, b = int(s["start"] * 100), int(last["end"] * 100)
            seg = energy[a:b]
            if len(seg):
                score += 10 * float(min(1.5, seg.mean() / p90))
        cat = "conseil" if _ADVICE.search(text) else "chiffre" if re.search(r"\d", text) else "hook" if _HOOK.search(t) else "autre"
        cands.append({"start_id": i, "end_id": j, "title": "", "hook": t, "category": cat, "score": int(min(100, score)),
                      "reason": "Sélection automatique sans IA : accroche en début, phrase complète en fin, débit vivant.",
                      "keywords": []})
    return finalize(cands, sents, words, n, min_s, max_s, engine="heuristique")
