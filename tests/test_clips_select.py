import json

import numpy as np
import pytest

from fake_anthropic import FakeAnthropic, error, message
from podstudio.clips import select as SEL
from podstudio.clips.sentences import bounds_from_sentences, build_sentences
from podstudio.media import MediaError


def make_words(seconds=620.0, wps=2.8, sentence_every=9, seed=0):
    """Transcript synthétique : phrases de 9 mots, ponctuées, deux locuteurs en alternance toutes les ~30 s."""
    rng = np.random.default_rng(seed)
    words, t, k = [], 1.0, 0
    vocab = ["marché", "location", "prix", "voyageurs", "annonce", "photos", "avis", "revenu", "calendrier", "conciergerie"]
    while t < seconds:
        spk = "Kays" if int(t // 30) % 2 == 0 else "Hugo"           # un locuteur par phrase
        for j in range(sentence_every):
            d = 1 / wps * rng.uniform(0.8, 1.2)
            w = vocab[(k + j) % len(vocab)]
            if j == 0:
                w = w.capitalize()
            if j == sentence_every - 1:
                w += "."
            words.append({"w": w, "start": round(t, 3), "end": round(t + d * 0.9, 3), "spk": spk})
            t += d
        t += rng.uniform(0.3, 0.8)
        k += 3
    return words


WORDS = make_words()
SENTS = build_sentences(WORDS)


def test_sentences_are_complete_units_with_speaker_changes():
    assert len(SENTS) > 20
    assert all(s["complete"] for s in SENTS[:20]) and all(s["a"] <= s["b"] for s in SENTS)
    assert all(SENTS[i]["end"] <= SENTS[i + 1]["start"] for i in range(len(SENTS) - 1))
    assert len({s["spk"] for s in SENTS}) == 2


def test_bounds_never_touch_neighbouring_words():
    a, b = bounds_from_sentences(SENTS, WORDS, 5, 9)
    first, last = SENTS[5], SENTS[9]
    assert a <= first["start"] and b >= last["end"]
    assert a >= WORDS[first["a"] - 1]["end"] and b <= WORDS[last["b"] + 1]["start"]


def raw(sa, sb, score=80, **kw):
    hook = SENTS[sa]["text"] if isinstance(sa, int) and 0 <= sa < len(SENTS) else "?"
    return dict({"start_id": sa, "end_id": sb, "title": f"Clip {sa}", "hook": hook, "category": "conseil",
                 "score": score, "reason": "parce que", "keywords": ["prix"]}, **kw)


def test_finalize_enforces_duration_boundaries_and_no_overlap():
    cands = [raw(10, 10, 90),                    # une seule phrase : trop courte -> étendue
             raw(30, 70, 85),                    # trop long -> raccourci par la fin
             raw(32, 40, 70),                    # chevauche le précédent : écarté
             raw(100, 104, 60), raw(900, 950, 99), raw("x", 3)]       # ids absurdes : ignorés
    out = SEL.finalize(cands, SENTS, WORDS, n=10, min_s=20, max_s=60)
    assert 2 <= len(out) <= 3
    for c in out:
        assert 20 <= c["dur"] <= 60, c["dur"]
        s, e = SENTS[c["sa"]], SENTS[c["sb"]]
        assert c["a"] <= s["start"] and c["b"] >= e["end"] and e["complete"]       # finit sur une phrase complète
        assert c["a"] >= WORDS[s["a"] - 1]["end"] if s["a"] else True
    assert all(min(a["b"], b["b"]) - max(a["a"], b["a"]) <= 0 for i, a in enumerate(out) for b in out[i + 1:])
    assert [c["score"] for c in out] == sorted((c["score"] for c in out), reverse=True)
    assert out[0]["id"] == "c01" and all(c["status"] == "pending" for c in out)


def test_finalize_caps_count_and_cleans_text():
    cands = [raw(i * 12, i * 12 + 4, 50 + i, title='  « Titre ' + "x" * 200 + ' »  ') for i in range(1, 15)]
    out = SEL.finalize(cands, SENTS, WORDS, n=5, min_s=15, max_s=60)
    assert len(out) == 5 and all(len(c["title"]) <= 80 for c in out)
    assert SEL.finalize([raw(3, 6, 150)], SENTS, WORDS, 5, 10, 60)[0]["score"] == 100


def test_heuristic_without_ai_returns_valid_clips():
    words = list(WORDS)
    words[40]["w"] = "Pourquoi"
    s2 = build_sentences(words)
    out = SEL.heuristic_candidates(s2, words, n=8, min_s=20, max_s=60, energy=np.abs(np.sin(np.arange(30000) / 40)) * 0.05)
    assert 3 <= len(out) <= 8 and all(c["engine"] == "heuristique" and 20 <= c["dur"] <= 60 for c in out)


# ---------------------------------------------------------------- appel à Claude (faux serveur local)
def good_body():
    return json.dumps({"clips": [
        {"start_id": 10, "end_id": 14, "title": "Le piège des prix", "hook": SENTS[10]["text"], "category": "conseil", "score": 91,
         "reason": "Conseil concret et chute.", "keywords": ["prix"]},
        {"start_id": 60, "end_id": 64, "title": "Ce chiffre surprend", "hook": SENTS[60]["text"], "category": "chiffre", "score": 74,
         "reason": "Chiffre inattendu.", "keywords": []}]})


def selector(srv, model="claude-opus-5-5"):
    return SEL.ClaudeSelector("sk-ant-test-key-1234567890", model, base_url=srv.url, max_retries=0)


def test_request_shape_and_parsing():
    srv = FakeAnthropic([(200, message(good_body()), None)])
    try:
        res = selector(srv).select(SENTS, n=2, min_s=20, max_s=60, context="Podcast sur la location courte durée")
    finally:
        srv.close()
    r = srv.requests[0]
    b = r["body"]
    assert r["headers"]["authorization"] == "Bearer sk-ant-test-key-1234567890" and "/v1/messages" in r["path"]
    assert b["model"] == "claude-opus-5-5" and b["max_tokens"] >= 4000
    assert "thinking" not in b and "temperature" not in b and "tool_choice" not in b      # interdits / inutiles sur Opus 5.5
    assert b["output_config"]["format"]["type"] == "json_schema" and b["output_config"]["effort"] == "high"
    assert "clips" in b["output_config"]["format"]["schema"]["properties"]
    assert b["fallbacks"] == "default" and "server-side-fallback" in r["headers"]["anthropic-beta"]
    assert "20" in b["system"] and "60" in b["system"] and "COMMENCE" in b["system"]
    u = b["messages"][0]["content"]
    assert "[10|" in u and SENTS[10]["text"] in u and "location courte durée" in u
    assert res["usage"] == {"input_tokens": 1234, "output_tokens": 456, "requests": 1} and len(res["raw"]) == 2
    clips = SEL.finalize(res["raw"], SENTS, WORDS, 5, 20, 60)
    assert clips[0]["title"] == "Le piège des prix" and clips[0]["score"] == 91 and clips[0]["keywords"] == ["prix"]


def test_unknown_new_options_degrade_gracefully():
    srv = FakeAnthropic([(400, error("invalid_request_error", "fallbacks: unknown field"), None),
                         (400, error("invalid_request_error", "output_config.format: schema not supported"), None),
                         (200, message("Voici : " + good_body()), None)])
    try:
        res = selector(srv).select(SENTS, 2, 20, 60)
    finally:
        srv.close()
    assert len(srv.requests) == 3 and len(res["raw"]) == 2
    assert "fallbacks" in srv.requests[0]["body"] and "fallbacks" not in srv.requests[1]["body"]
    assert "format" not in srv.requests[2]["body"]["output_config"]           # dernier recours : JSON dans le texte


@pytest.mark.parametrize("status,payload,hdr,expect", [
    (401, error("authentication_error", "invalid x-api-key"), None, "clé API Claude est refusée"),
    (429, error("rate_limit_error", "slow down"), {"retry-after": "42"}, "42 s"),
    (404, error("not_found_error", "model: x"), None, "Modèle introuvable"),
    (500, error("api_error", "oups"), None, r"Erreur de l'API Claude \(500\)"),
    (400, error("invalid_request_error", "Your credit balance is too low"), None, "crédit"),
])
def test_api_errors_are_explained_in_french(status, payload, hdr, expect):
    srv = FakeAnthropic([(status, payload, hdr)])
    try:
        with pytest.raises(MediaError, match=expect):
            selector(srv).select(SENTS, 2, 20, 60)
    finally:
        srv.close()


def test_unreachable_server_and_bad_answers():
    s = SEL.ClaudeSelector("sk-ant-test-key-1234567890", base_url="http://127.0.0.1:9", max_retries=0)
    with pytest.raises(MediaError, match="joindre l'API Claude"):
        s.select(SENTS, 2, 20, 60)
    for body, expect in (("pas du json du tout", "pas de JSON"), ('{"clips": 3}', "liste de clips")):
        srv = FakeAnthropic([(200, message(body), None)])
        try:
            with pytest.raises(MediaError, match=expect):
                selector(srv).select(SENTS, 2, 20, 60)
        finally:
            srv.close()
    srv = FakeAnthropic([(200, message("", stop="refusal"), None)])
    try:
        with pytest.raises(MediaError, match="refusé"):
            selector(srv).select(SENTS, 2, 20, 60)
    finally:
        srv.close()


def test_sonnet_uses_plain_endpoint_without_fallbacks():
    srv = FakeAnthropic([(200, message(good_body(), model="claude-sonnet-5-5"), None)])
    try:
        selector(srv, "claude-sonnet-5-5").select(SENTS, 2, 20, 60)
    finally:
        srv.close()
    assert "fallbacks" not in srv.requests[0]["body"] and "anthropic-beta" not in srv.requests[0]["headers"]
