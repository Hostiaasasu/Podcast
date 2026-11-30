import json
import wave
from pathlib import Path

import numpy as np
import pytest

from podstudio import importer
from podstudio.jobs import JobManager
from podstudio.pipeline import run_pipeline
from podstudio.project import ProjectStore
from podstudio.transcribe.backends import FakeTranscriber
from podstudio.transcribe.run import attribute_speakers, chunk_bounds
from podstudio.transcript import (apply_glossary, build_segments, global_replace, parse_glossary,
                                  replace_range, to_srt, to_txt)
from synth import speech_like, warp, write_wav16, write_wav24

SR = 48000


def W(w, s, e, **k):
    return dict(w=w, start=s, end=e, **k)


# ---------------------------------------------------------------- glossaire
def test_glossary_fixes_variants_and_keeps_timing_and_punctuation():
    words = [W("Bonjour,", 0, .4), W("hostia", .5, .9), W("gère", 1, 1.3), W("ostiah.", 1.4, 1.8),
             W("Airbnb", 2, 2.4), W("lyon", 2.5, 2.9), W("final", 3, 3.2), W("cut", 3.3, 3.6)]
    g = parse_glossary("Hostiaa\nAirBnB = air b n b\nFinal Cut\n")
    out, ch = apply_glossary(words, g)
    texts = [w["w"] for w in out]
    assert texts[1] == "Hostiaa" and texts[3] == "Hostiaa."
    assert "AirBnB" in texts
    assert out[1]["start"] == .5 and out[1]["end"] == .9
    assert len(ch) >= 3


def test_glossary_does_not_touch_unrelated_words():
    words = [W("hôtel", 0, .4), W("lion", .5, .9), W("histoire", 1, 1.4)]
    out, ch = apply_glossary(words, parse_glossary("Hostiaa\nLyon"))
    assert [w["w"] for w in out] == ["hôtel", "lion", "histoire"] and not ch


def test_global_replace_multi_word_and_count():
    words = [W("on", 0, .2), W("a", .3, .4), W("air", .5, .7), W("b", .7, .8), W("n", .8, .9), W("b,", .9, 1.0),
             W("et", 1.1, 1.2), W("airbnb", 1.3, 1.6)]
    out, n = global_replace(words, "air b n b", "Airbnb")
    assert n == 1 and [w["w"] for w in out][2:4] == ["Airbnb,", "et"]
    out2, n2 = global_replace(out, "airbnb", "Airbnb")
    assert n2 == 2 and all(w["w"] in ("on", "a", "Airbnb,", "et", "Airbnb") for w in out2)


def test_edit_line_redistributes_times():
    words = [W("a", 0, 1), W("b", 1, 2), W("c", 2, 3)]
    out = replace_range(words, 0, 2, "un deux trois quatre")
    assert len(out) == 4 and out[0]["start"] == 0 and out[-1]["end"] == 3
    assert all(out[i]["end"] <= out[i + 1]["start"] + 1e-6 for i in range(3))


def test_srt_format_and_speaker_segments():
    words = [W("Bonjour", 0, .5, spk="A"), W("à", .6, .8, spk="A"), W("tous.", .9, 1.3, spk="A"),
             W("Salut", 1.5, 2.0, spk="B")]
    segs = build_segments(words)
    assert [s["spk"] for s in segs] == ["A", "B"]
    srt = to_srt(words)
    assert "00:00:00,000 --> 00:00:01,3" in srt and srt.startswith("1\n")
    assert "A : Bonjour à tous." in to_txt(words)


# ---------------------------------------------------------------- locuteurs
def test_speaker_by_dominant_mic_ignores_bleed_and_silence_hallucinations():
    n = 3000   # 30 s à 100 Hz
    a = np.zeros(n); b = np.zeros(n)
    a[100:500] = 1.0; b[100:500] = 0.12      # A parle, B capte A à -18 dB
    b[1000:1500] = 0.5; a[1000:1500] = 0.06  # B parle (micro moins fort), A capte B
    words = [W("un", 1.2, 1.6), W("deux", 10.5, 10.9), W("fantôme", 20.0, 20.4)]
    out, info = attribute_speakers(words, {"Kays": a, "Hugo": b})
    assert [w["spk"] for w in out] == ["Kays", "Hugo"]
    assert info["dropped_silent"] == 1


def test_chunks_cut_in_silence():
    sr = 16000
    x = (speech_like(900, sr=sr, seed=2) * 32767).astype("<i2")
    b = chunk_bounds(x, len(x) / sr)
    assert len(b) >= 3 and b[0][0] == 0 and abs(b[-1][1] - 900) < 0.01
    assert all(abs(b[i][1] - b[i + 1][0]) < 1e-9 for i in range(len(b) - 1))
    for _, cut in b[:-1]:
        seg = np.abs(x[int(cut * sr) - 1600: int(cut * sr) + 1600]).mean()
        assert seg < np.abs(x).mean()      # on coupe dans un creux


# ---------------------------------------------------------------- pipeline complet
@pytest.fixture
def episode(tmp_path):
    store = ProjectStore(tmp_path / "w")
    p = store.create("Épisode test")
    d = tmp_path / "src"
    d.mkdir()
    a = speech_like(660, seed=1)            # Kays : parle
    b = speech_like(660, seed=2)            # Hugo
    # chacun parle surtout sur son micro ; l'autre en capte un peu (diaphonie)
    ma, mb = a + 0.1 * b, b + 0.1 * a
    write_wav24(d / "kays.wav", ma); write_wav24(d / "hugo.wav", mb)
    cam = warp(ma + mb, 5.5, 1 + 90e-6)
    write_wav16(d / "cam1.wav", cam)
    return store, p["id"], d, ma, mb


def test_pipeline_end_to_end_with_resume(episode):
    store, pid, d, ma, mb = episode
    jm = JobManager(store)
    r = importer.import_paths(store, pid, [str(d / "kays.wav"), str(d / "hugo.wav")])
    assert [m["role"] for m in r["added"]] == ["mic", "mic"]
    tr = FakeTranscriber(fail_after=1)                 # plante au 2e morceau
    store.mutate(pid, lambda x: None)
    j = jm.submit(pid, "analyse", lambda ctx: run_pipeline(ctx, store, pid, tr, do_proxies=False))
    j = jm.wait(j["id"], 120)
    assert j["status"] == "failed" and "plantage" in j["error"]
    chunks = sorted((store.work_dir(pid) / "chunks").glob("c*.json"))
    assert len(chunks) == 1                            # le 1er morceau est conservé
    tr2 = FakeTranscriber()                            # reprise
    j2 = jm.wait(jm.submit(pid, "analyse", lambda ctx: run_pipeline(ctx, store, pid, tr2, do_proxies=False))["id"], 120)
    assert j2["status"] == "done", j2
    assert tr2.calls == len(list((store.work_dir(pid) / "chunks").glob("c*.json"))) - 1   # n'a pas refait le 1er
    t = json.loads((store.path(pid) / "transcript" / "transcript.json").read_text())
    ws = t["words"]
    assert len(ws) > 200 and all(ws[i]["start"] <= ws[i + 1]["start"] + 1e-6 for i in range(len(ws) - 1))
    assert {w["spk"] for w in ws} == {"kays", "hugo"} or {w["spk"] for w in ws} == {"Kays", "Hugo"} or len({w["spk"] for w in ws}) == 2


def test_pipeline_cancel_is_clean(episode):
    store, pid, d, *_ = episode
    jm = JobManager(store)
    importer.import_paths(store, pid, [str(d / "kays.wav")])
    j = jm.submit(pid, "analyse", lambda ctx: (ctx.cancel.set(), run_pipeline(ctx, store, pid, FakeTranscriber(), do_proxies=False)))
    assert jm.wait(j["id"], 60)["status"] == "cancelled"


def test_interrupted_jobs_are_flagged_on_restart(episode):
    store, pid, *_ = episode
    jobs = store.path(pid) / "jobs"
    jobs.mkdir()
    (jobs / "x.json").write_text(json.dumps({"id": "x", "project": pid, "status": "running", "message": ""}))
    assert JobManager(store).mark_interrupted() == 1
    assert json.loads((jobs / "x.json").read_text())["status"] == "interrupted"
