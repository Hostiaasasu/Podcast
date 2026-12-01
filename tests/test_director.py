import numpy as np
import pytest

from podstudio.media import MediaError
from podstudio.multicam import director as D

HOP = 0.01
CAMS = {"wide": "W", "close": {"Kays": "A", "Hugo": "B"}}
AVAIL = {"W": (-5.0, 1e9), "A": (-5.0, 1e9), "B": (-5.0, 1e9)}


def envs_from(intervals_a, intervals_b, total=60.0, gain_b=0.35, bleed=0.1, seed=0):
    """Enveloppes 100 Hz de deux micros : chacun capte l'autre un peu (diaphonie), B est plus faible."""
    rng = np.random.default_rng(seed)
    n = int(total / HOP)
    ma, mb = np.zeros(n), np.zeros(n)
    for s, e in intervals_a:
        ma[int(s / HOP): int(e / HOP)] = 1
    for s, e in intervals_b:
        mb[int(s / HOP): int(e / HOP)] = 1
    syl = lambda: 0.6 + 0.4 * np.abs(np.sin(np.arange(n) * HOP * 2 * np.pi * 3.1 + rng.uniform(0, 6)))
    sa, sb = syl(), syl()                  # la diaphonie suit la voix d'origine : même modulation sur les deux micros
    ea = 0.06 * ma * sa + 0.06 * bleed * gain_b * mb * sb + 0.0007
    eb = 0.06 * gain_b * mb * sb + 0.06 * bleed * ma * sa + 0.0007
    return {"Kays": ea, "Hugo": eb}


A_TURNS = [(1.0, 8.0), (13.0, 19.0), (24.0, 44.0)]
B_TURNS = [(8.5, 12.5), (19.5, 23.5), (36.0, 39.0), (44.5, 50.0)]      # 36-39 : voix superposées avec Kays
BACKCHANNEL = [(16.0, 16.6)]                                             # un « mm » de 0,6 s


def plan(**kw):
    envs = envs_from(A_TURNS, B_TURNS + BACKCHANNEL)
    return D.build_plan(envs, CAMS, AVAIL, 60.0, 25.0, kw or None), envs


def cam_at(p, t):
    return next(s["cam"] for s in p["shots"] if s["a"] <= t < s["b"])


def test_close_on_who_speaks_wide_on_overlap():
    p, _ = plan()
    assert cam_at(p, 4.0) == "A" and cam_at(p, 10.5) == "B" and cam_at(p, 21.5) == "B"
    assert cam_at(p, 46.5) == "B"
    assert cam_at(p, 37.5) == "W"                          # les deux parlent : plan large
    assert cam_at(p, 28.0) == "A" or cam_at(p, 28.0) == "W"


def test_minimum_shot_length_and_no_machine_gun_cuts():
    p, _ = plan()
    d = [s["b"] - s["a"] for s in p["shots"]]
    assert min(d) >= 2.0 - 0.05, d
    assert p["stats"]["cuts_per_min"] < 14


def test_short_interjection_does_not_change_shot():
    p, _ = plan()
    # le « mm » de Hugo à 16,0-16,6 pendant que Kays parle : on reste sur Kays
    assert cam_at(p, 16.3) == "A"


def test_long_monologue_gets_wide_breathers():
    envs = envs_from([(1.0, 34.0)], [(35.0, 40.0)])                    # Kays parle 33 s d'affilée
    p = D.build_plan(envs, CAMS, AVAIL, 60.0, 25.0)
    mono = [s for s in p["shots"] if s["why"] == "respiration"]
    assert len(mono) >= 1 and all(2.0 <= s["b"] - s["a"] <= 3.2 for s in mono)
    assert all(1.0 <= s["a"] <= 34.0 for s in mono)
    close = [s for s in p["shots"] if s["cam"] == "A" and s["why"] != "respiration"]
    assert all(s["b"] - s["a"] >= 2.0 - 0.05 for s in close)           # les plans serrés restent assez longs
    assert all(s["b"] - s["a"] <= 14.5 + 2.6 for s in close)           # et on ne reste pas > ~14 s sans respirer


def test_cut_happens_slightly_before_the_next_person_speaks():
    p, _ = plan()
    cut = next(s["a"] for s in p["shots"] if s["cam"] == "B" and 8.0 < s["a"] < 9.5)
    assert 8.0 <= cut <= 8.5 - 0.05                        # Hugo commence à 8,5 : coupe avant


def test_shots_are_contiguous_on_the_frame_grid_and_trimmed():
    p, _ = plan()
    sh = p["shots"]
    assert all(abs(a["b"] - b["a"]) < 1e-9 for a, b in zip(sh, sh[1:]))
    assert all(abs(s["a"] * 25 - round(s["a"] * 25)) < 1e-6 for s in sh)
    assert 0.3 < p["trim"][0] < 1.2 and 50.0 < p["trim"][1] < 51.5          # blanc de tête/queue retiré


def test_zoom_only_on_emphasis_in_close_shots_and_not_too_often():
    envs = envs_from(A_TURNS, B_TURNS)
    # un vrai pic d'emphase de Kays à t=31 s
    n = len(envs["Kays"]); i = int(31.0 / HOP)
    envs["Kays"][i - 25: i + 25] *= 2.6
    p = D.build_plan(envs, CAMS, AVAIL, 60.0, 25.0, {"zoom_pct": 8})
    z = p["zooms"]
    assert any(abs(e["t"] - 31.0) < 0.6 for e in z), z
    ts = [e["t"] for e in z]
    assert all(b - a >= 9.0 for a, b in zip(ts, ts[1:]))                      # jamais plus d'un toutes les 9 s
    wide = [(s["a"], s["b"]) for s in p["shots"] if s["kind"] == "wide"]
    assert not any(a <= e["t"] < b for e in z for a, b in wide)             # pas de zoom sur un plan large
    assert D.build_plan(envs, CAMS, AVAIL, 60.0, 25.0, {"zoom_pct": 0})["zooms"] == []


def test_camera_availability_falls_back_to_other_cameras():
    avail = dict(AVAIL, A=(20.0, 1e9))                    # la caméra de Kays n'enregistre qu'à partir de 20 s
    envs = envs_from(A_TURNS, B_TURNS)
    p = D.build_plan(envs, CAMS, avail, 60.0, 25.0)
    assert cam_at(p, 4.0) == "W"                          # pas d'image de A avant 20 s -> plan large
    assert cam_at(p, 30.0) in ("A", "W")


def test_missing_cameras_are_handled_gracefully():
    envs = envs_from(A_TURNS, B_TURNS)
    only_wide = D.build_plan(envs, {"wide": "W", "close": {}}, AVAIL, 60.0, 25.0)
    assert {s["cam"] for s in only_wide["shots"]} == {"W"} and len(only_wide["shots"]) == 1
    no_wide = D.build_plan(envs, {"wide": None, "close": {"Kays": "A", "Hugo": "B"}}, AVAIL, 60.0, 25.0)
    assert {s["cam"] for s in no_wide["shots"]} <= {"A", "B"}
    with pytest.raises(MediaError, match="caméra"):
        D.build_plan(envs, {"wide": None, "close": {}}, AVAIL, 60.0, 25.0)


def test_manual_edits_are_validated_in_french():
    ok = [{"a": 0, "b": 5, "cam": "A"}, {"a": 5, "b": 9, "cam": "B"}]
    assert len(D.validate_shots(ok, {"A", "B"}, 60.0)) == 2
    with pytest.raises(MediaError, match="trou"):
        D.validate_shots([{"a": 0, "b": 5, "cam": "A"}, {"a": 6, "b": 9, "cam": "B"}], {"A", "B"}, 60.0)
    with pytest.raises(MediaError, match="caméra inconnue"):
        D.validate_shots([{"a": 0, "b": 5, "cam": "Z"}], {"A"}, 60.0)
    with pytest.raises(MediaError, match="trop court"):
        D.validate_shots([{"a": 0, "b": 0.1, "cam": "A"}], {"A"}, 60.0)


def test_heavy_crosstalk_does_not_force_wide_shots():
    """Micros mal placés : l'autre voix est captée à -6 dB seulement. On doit quand même suivre celui qui parle."""
    envs = envs_from(A_TURNS, B_TURNS, bleed=0.5, gain_b=1.0)
    p = D.build_plan(envs, CAMS, AVAIL, 60.0, 25.0)
    assert cam_at(p, 4.0) == "A" and cam_at(p, 10.5) == "B" and cam_at(p, 21.5) == "B"
    wide = sum(s["b"] - s["a"] for s in p["shots"] if s["kind"] == "wide")
    assert wide < 0.35 * (p["trim"][1] - p["trim"][0])


def test_window_normalisation_uses_whole_episode_levels():
    """Extrait où Kays parle seul : la diaphonie sur le micro de Hugo ne doit pas passer pour de la parole."""
    envs = envs_from(A_TURNS, B_TURNS)
    ref = {k: float(np.percentile(v, 95)) for k, v in envs.items()}
    w0, w1 = int(24.5 / HOP), int(34.5 / HOP)
    win = {k: v[w0:w1] for k, v in envs.items()}
    p = D.normalize({})
    assert D.activity(win, p)["Hugo"].mean() > 0.5, "sans niveaux de référence, la diaphonie ressemble à de la parole"
    assert D.activity(win, p, ref)["Hugo"].mean() < 0.05
    good = D.build_plan(win, CAMS, AVAIL, 10.0, 25.0, {"trim_ends": False, "allow_wide": False}, ref)
    assert {s["cam"] for s in good["shots"]} == {"A"}


def test_no_wide_mode_keeps_the_speaker_even_without_close_camera():
    envs = envs_from(A_TURNS, B_TURNS)
    p = D.build_plan(envs, {"wide": "W", "close": {"Kays": "A"}}, AVAIL, 60.0, 25.0, {"allow_wide": False, "trim_ends": False})
    hugo = [s for s in p["shots"] if s["cam"] == "W"]
    assert hugo and all(s["speaker"] == "Hugo" for s in hugo)            # le plan large est cadré sur Hugo (clips verticaux)
