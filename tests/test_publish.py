import json
import os
import subprocess
import time

os.environ["PODSTUDIO_X264_PRESET"] = "ultrafast"
import pytest
from fastapi.testclient import TestClient

from fake_anthropic import FakeAnthropic, message
from podstudio import media as M
from podstudio.clips import service as CS
from podstudio.clips.sentences import build_sentences
from podstudio.publish import images, pack as PK, texts as TX
from podstudio.server import create_app
from scenario import Ctx, build_single_show


def W(words, spk="A"):
    out, t = [], 0.0
    for sent in words:
        for w in sent.split():
            out.append({"w": w, "start": round(t, 2), "end": round(t + 0.3, 2), "spk": spk})
            t += 0.32
        t += 1.0
    return out


def fake_sents(n=12, step=40.0):
    return [{"i": i, "a": i, "b": i, "start": i * step, "end": i * step + 5, "spk": "A", "complete": True,
             "text": f"Ceci est la phrase numéro {i} qui parle de location courte durée et de prix."} for i in range(n)]


def test_fix_chapters_rules(monkeypatch):
    s = fake_sents(12, 40.0)                                      # 0, 40, 80 … 440 s ; durée 450
    items = [{"sentence_id": 5, "title": "Cinq"}, {"sentence_id": 1, "title": "Trop proche"}, {"sentence_id": 3, "title": "Trois " * 30},
             {"sentence_id": 99, "title": "Hors"}, {"sentence_id": 11, "title": "Trop tard"}]
    ch = TX.fix_chapters(items, s, 450.0)
    assert ch[0]["t"] == 0.0 and ch[0]["title"] == "Introduction"            # le premier est toujours à 0:00
    assert [c["t"] for c in ch] == sorted(c["t"] for c in ch)
    assert all(b["t"] - a["t"] >= TX.MIN_GAP_S for a, b in zip(ch, ch[1:]))
    assert all(len(c["title"]) <= 60 for c in ch) and all(c["t"] <= 450 - 30 for c in ch)
    assert 99 not in [c["sent"] for c in ch]


def test_quote_is_verbatim_and_titles_clean():
    s = fake_sents(6)
    s[2]["text"] = "Le vrai secret c'est de ne jamais baisser ses prix avant d'avoir testé la demande locale."
    raw = {"titles": ["«  Un titre  »", "Un titre", "x" * 150, ""], "description": " Bonjour ", "chapters": [], "show_notes": ["a", " ", "b"],
           "hashtags": ["#Location Courte", "airbnb", "AIRBNB", "é-t é!"], "quote_sentence_id": 2}
    t = TX.finalize(raw, s, 300.0, "Mon épisode")
    assert t["quote"]["text"] == s[2]["text"] and t["quote"]["sent"] == 2         # recopiée, jamais reformulée
    assert len(t["titles"]) == 3 and all(len(x) <= TX.YT_TITLE_MAX for x in t["titles"]) and t["titles"][0] == "Un titre"
    assert t["hashtags"] == ["LocationCourte", "airbnb", "été"] and t["show_notes"] == ["a", "b"]
    bad = TX.finalize(dict(raw, quote_sentence_id=999), s, 300.0, "X")
    assert bad["quote"]["text"] in [x["text"] for x in s]                         # id invalide : une vraie phrase quand même


def test_parse_robust():
    assert TX.parse('Voici : {"titles": []} fin')["titles"] == []
    with pytest.raises(Exception, match="pas lisible"):
        TX.parse("pas du json")


def test_heuristic_without_ai():
    words = W([f"phrase {i} sur la location courte durée et la conciergerie airbnb pricing." for i in range(60)])
    s = build_sentences(words)
    t = TX.heuristic(s, words[-1]["end"], "Mon podcast")
    assert t["engine"] == "heuristique" and len(t["titles"]) == 3 and t["chapters"][0]["t"] == 0.0 and len(t["chapters"]) >= 3
    assert t["quote"]["text"] in [x["text"] for x in s] and t["description"]


def test_chapters_text_format():
    ch = [{"t": 0, "title": "Intro"}, {"t": 95, "title": "Deux"}, {"t": 3725, "title": "Trois"}]
    assert PK.chapters_text(ch, 4000) == "0:00:00 Intro\n0:01:35 Deux\n1:02:05 Trois"
    assert PK.chapters_text(ch[:2], 600) == "0:00 Intro\n1:35 Deux"


def test_timemap_cuts():
    segs = [{"a": 2.0, "b": 10.0}, {"a": 14.0, "b": 20.0}]
    tm = PK.TimeMap(segs, 30.0)
    assert tm.total == 14.0
    assert tm.t(0.0) == 0.0 and tm.t(5.0) == 3.0 and tm.t(12.0) == 8.0 and tm.t(16.0) == 10.0 and tm.t(99.0) == 14.0
    assert PK.TimeMap(None, 30.0).t(7.0) == 7.0


def test_cover_and_thumbnail(tmp_path):
    from PIL import Image
    brand = {"colors": {"primary": "#FF4F6E", "text": "#FFFFFF", "accent": "#FF4F6E", "dark": "#17102E"}, "font_file": "", "logo": ""}
    title = "Pourquoi 90 % des hôtes baissent leurs prix trop tôt et perdent des milliers d'euros"
    c = images.make_card(brand, title, "Le Podcast", "Épisode 12", (3000, 3000), tmp_path / "c.jpg")
    t = images.make_card(brand, title, "Le Podcast", "Épisode 12", (1280, 720), tmp_path / "t.jpg", max_bytes=1_900_000)
    assert Image.open(c).size == (3000, 3000) and Image.open(t).size == (1280, 720) and t.stat().st_size < 2_000_000
    assert all(abs(a - b) <= 3 for a, b in zip(Image.open(c).convert("RGB").getpixel((10, 1500)), (23, 16, 46)))      # fond de la marque (JPEG : ±3)
    # le texte est bien dessiné (la zone du titre contient du blanc)
    box = Image.open(c).convert("RGB").crop((240, 600, 2760, 1440))
    assert max(box.getdata(), key=lambda p: sum(p))[0] > 240


def ffprobe_out(path, ffm=None):
    return subprocess.run([M.ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr


def wait_kind(c, pid, kind, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = next(x for x in c.get(f"/api/projects/{pid}/jobs").json() if x["kind"] == kind)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.4)
    raise TimeoutError


def test_publication_api_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(TX, "MIN_GAP_S", 5.0)
    store, pid = build_single_show(tmp_path / "show", seconds=34.0)
    sents, words = CS.sentences_of(store, pid)
    assert len(sents) >= 4
    # un rush coupé (la ligne de temps publiée est donc plus courte que l'enregistrement)
    from podstudio.rush import render as RR
    mid = next(m["id"] for m in store.load(pid)["media"] if m["role"] in ("camera", "mic", "audio", "video") or True)
    rep = RR.run_rush(Ctx(), store, pid, mid, RR.normalize({"formats": ["16:9"], "subtitles": False, "quality": "standard", "engine": "ffmpeg"}), name="rush")
    mp4 = list((store.path(pid) / "exports").glob("rush*.mp4"))
    assert mp4
    final_s = rep["edl"]["final_s"]; orig_s = rep["edl"]["original_s"]
    assert final_s < orig_s - 2
    body = json.dumps({"titles": ["Le titre promesse", "Une question ?", "Un titre direct"], "description": "Para 1.\n\nPara 2.",
                       "chapters": [{"sentence_id": i, "title": f"Sujet {i}"} for i in range(len(sents))],
                       "show_notes": ["Point un.", "Point deux."], "hashtags": ["#location", "airbnb"], "quote_sentence_id": 1})
    srv = FakeAnthropic([(200, message(body, usage=(3000, 500)), None)])
    monkeypatch.setenv("PODSTUDIO_ANTHROPIC_BASE_URL", srv.url)
    app = create_app(fake_audio=True, workdir=str(store.workdir))
    try:
        with TestClient(app) as c:
            st = c.get(f"/api/projects/{pid}/publish").json()
            assert st["texts"] is None and st["has_transcript"] and st["videos"] and st["has_rush_edl"]
            # sans clé : message clair
            c.post(f"/api/projects/{pid}/publish/texts", json={"settings": {"mode": "claude"}})
            j = wait_kind(c, pid, "publish-texts")
            assert j["status"] == "failed" and "clé API" in j["error"]
            c.put("/api/settings/claude", json={"api_key": "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
            assert c.post(f"/api/projects/{pid}/publish/texts", json={"settings": {"mode": "claude", "language": "français"}}).status_code == 200
            j = wait_kind(c, pid, "publish-texts")
            assert j["status"] == "done", j
            req = srv.requests[-1]["body"]
            assert "Tu n'inventes RIEN" in req["system"] and req["messages"][0]["content"].count("[") >= len(sents)
            t = c.get(f"/api/projects/{pid}/publish").json()["texts"]
            assert t["titles"][0] == "Le titre promesse" and t["engine"] == "claude" and t["quote"]["text"] == sents[1]["text"]
            assert t["chapters"][0]["t"] == 0.0 and len(t["chapters"]) >= 3 and t["hashtags"] == ["location", "airbnb"]
            # édition : titre choisi + chapitre déplacé ; entrées invalides refusées
            assert c.patch(f"/api/projects/{pid}/publish/texts", json={"title_idx": 1}).json()["title_idx"] == 1
            assert c.patch(f"/api/projects/{pid}/publish/texts", json={"titles": ["", "b", "c"]}).status_code == 400
            assert c.patch(f"/api/projects/{pid}/publish/texts", json={"chapters": [{"t": 7, "title": "Début"}, {"t": 3, "title": "Avant"}]}).json()["chapters"][0]["t"] == 0.0
            c.patch(f"/api/projects/{pid}/publish/texts", json={"chapters": t["chapters"]})
            # pack
            s = {"show": "Le Podcast", "episode": "12", "author": "Hostiaa", "video": mp4[0].name, "include_wav": False,
                 "links": "https://hostiaa.fr"}
            assert c.post(f"/api/projects/{pid}/publish/build", json={"settings": s}).status_code == 200
            j = wait_kind(c, pid, "publish-build")
            assert j["status"] == "done", j
            r = c.get(f"/api/projects/{pid}/publish").json()["result"]
            d = os.path.join(r["dir"])
            names = set(os.listdir(d))
            assert {"episode.mp3", "episode.mp4", "cover-3000.jpg", "cover-1400.jpg", "youtube-vignette-1280x720.jpg", "transcript.srt",
                    "transcript.txt", "chapters.txt", "youtube.txt", "spotify.txt", "publication.md", "citation.txt", "LISEZ-MOI.txt"} <= names
            assert r["timeline"] == "rush" and r["audio"] == "video" and abs(r["duration"] - final_s) < 1.5
            info = ffprobe_out(os.path.join(d, "episode.mp3"))
            assert "Chapter #0:1" in info and "Hostiaa" in info and "Le Podcast" in info and "attached pic" in info and "192 kb/s" in info
            assert "title           : Une question ?" in info                      # le titre choisi
            # chapitres projetés sur la ligne de temps COUPÉE : jamais au-delà de la durée publiée, strictement croissants
            ts = [c_["t"] for c_ in r["chapters"]]
            assert ts[0] == 0.0 and ts == sorted(ts) and ts[-1] < r["duration"] and all(b - a >= 10 for a, b in zip(ts, ts[1:]))
            srt = open(os.path.join(d, "transcript.srt"), encoding="utf-8").read()
            last = srt.strip().split("\n\n")[-1].split("\n")[1].split(" --> ")[1]
            h, m_, s_ = last.replace(",", ".").split(":")
            assert int(h) * 3600 + int(m_) * 60 + float(s_) <= r["duration"] + 1.0
            yt = open(os.path.join(d, "youtube.txt"), encoding="utf-8").read()
            assert yt.startswith("TITRE\nUne question ?") and "#location" in yt and "https://hostiaa.fr" in yt
            assert any("Moins de 3 chapitres" in w for w in r["warnings"]) and "0:00" not in yt     # 2 chapitres : YouTube les ignorerait, on le dit
            assert any("1080p" in w for w in r["warnings"])                                         # vidéo de test en 720p
            assert open(os.path.join(d, "chapters.txt"), encoding="utf-8").read().startswith("0:00 Sujet 0")
            assert "Points clés" in open(os.path.join(d, "spotify.txt"), encoding="utf-8").read()
            assert c.get(f"/api/projects/{pid}/publish-file/{r['slug']}/youtube.txt").status_code == 200
            assert c.get(f"/api/projects/{pid}/publish-file/{r['slug']}/..%2Fpublication.json").status_code == 404
            assert c.get(f"/api/projects/{pid}/publish-file/{r['slug']}/episode.wav").status_code == 404
            from PIL import Image
            assert Image.open(os.path.join(d, "cover-3000.jpg")).size == (3000, 3000)
            # vidéo introuvable / audio impossible : erreurs claires, sans job
            bad = c.post(f"/api/projects/{pid}/publish/build", json={"settings": {"audio": "final", "video": mp4[0].name}})
            assert bad.status_code == 400 and "Audio pro" in bad.json()["detail"]
    finally:
        srv.close()


def test_audio_only_pack_with_wav_master(tmp_path, monkeypatch):
    """Épisode complet : audio pro -> MP3 + WAV maître, chapitres à leur minute d'origine, sans vidéo."""
    from podstudio.audio import master, process as P
    from podstudio.publish import service as PS
    from scenario import build_multicam_show
    monkeypatch.setenv("PODSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(TX, "MIN_GAP_S", 5.0)
    store, pid = build_multicam_show(tmp_path / "show")
    rep = master.run_audio(Ctx(), store, pid, P.PRESETS["Podcast pro"])
    sents, words = CS.sentences_of(store, pid)
    raw = {"titles": ["A", "B", "C"], "description": "Desc", "show_notes": ["n"], "hashtags": ["x"], "quote_sentence_id": 0,
           "chapters": [{"sentence_id": i, "title": f"Sujet {i}"} for i in range(len(sents))]}
    t = TX.finalize(raw, sents, words[-1]["end"], "Épisode test")
    store.mutate(pid, lambda d: d.setdefault("publication", {}).update({"texts": t}))
    with pytest.raises(Exception, match="Aucune vidéo"):
        PK.resolve_sources(store, pid, PK.normalize({"audio": "video"}))
    out = PK.build_pack(Ctx(), store, pid, {"show": "Le Podcast", "include_wav": True})
    d = out["dir"]
    assert out["timeline"] == "source" and out["audio"] == "final" and "episode.mp4" not in os.listdir(d)
    assert {"episode.mp3", "episode-master.wav"} <= set(os.listdir(d))
    assert abs(out["duration"] - rep["duration_s"]) < 1.5            # sans vidéo : durée de l'audio
    src_t = {round(c["t"], 2) for c in t["chapters"]}
    assert out["chapters"][0]["t"] == 0.0 and all(round(c["t"], 2) in src_t for c in out["chapters"])   # ligne de temps source : minutes inchangées
    mp3 = ffprobe_out(os.path.join(d, "episode.mp3"))
    assert "Chapter #0:" in mp3 and "stereo" in mp3 and "44100 Hz" in mp3
    wav = ffprobe_out(os.path.join(d, "episode-master.wav"))
    assert "pcm_s24le" in wav and "title           : A" in wav
    res = M.probe(os.path.join(d, "episode.mp3"))
    assert abs(res.duration - rep["duration_s"]) < 1.0
    assert not [w for w in out["warnings"] if "vidéo" in w.lower()]
