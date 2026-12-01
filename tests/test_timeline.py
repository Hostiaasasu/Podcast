import re
from xml.etree import ElementTree as ET

from podstudio.multicam import timeline as TL

SHOTS = [{"a": 2.0, "b": 6.0, "cam": "A", "why": "Kays parle"}, {"a": 6.0, "b": 9.2, "cam": "B", "why": "Hugo parle"},
         {"a": 9.2, "b": 12.0, "cam": "W", "why": "respiration"}]
CAMS = {"A": {"name": "serre-kays.mp4", "reel": "CAM1", "path": "/tmp/serre-kays.mp4", "duration": 300.0, "offset_s": -1.4, "scale": 1.0},
        "B": {"name": "serre-hugo.mp4", "reel": "CAM2", "path": "/tmp/serre-hugo.mp4", "duration": 300.0, "offset_s": 0.6, "scale": 1 - 80e-6},
        "W": {"name": "large.mp4", "reel": "CAM3", "path": "/tmp/large.mp4", "duration": 310.0, "offset_s": 3.2, "scale": 1 + 60e-6}}


def tc_to_frames(tc, fps=25):
    h, m, s, f = map(int, tc.split(":"))
    return ((h * 60 + m) * 60 + s) * fps + f


def test_timecode_and_ntsc_frame_duration():
    assert TL.timecode(25 * 3661 + 7, 25) == "01:01:01:07"
    assert TL.frame_duration(29.97) == (1001, 30000) and TL.frame_duration(25) == (1, 25)


def test_edl_events_cover_the_timeline_without_gaps_and_use_camera_time():
    edl = TL.to_edl(SHOTS, CAMS, "mix.wav", 25.0, "Épisode 12", audio_start=0.0)
    ev = [l for l in edl.splitlines() if re.match(r"^\d{3} ", l)]
    assert len(ev) == 4 and edl.startswith("TITLE:") and "FCM: NON-DROP FRAME" in edl
    rec = [(tc_to_frames(l.split()[-2]), tc_to_frames(l.split()[-1])) for l in ev[:3]]
    assert rec[0][0] == 3600 * 25 and all(a[1] == b[0] for a, b in zip(rec, rec[1:]))       # pas de trou
    assert rec[-1][1] - rec[0][0] == 10 * 25                                                  # 12,0 - 2,0 s
    # 1er plan : caméra A, décalage -1,4 s : à t=2,0 s des micros, la caméra est à 0,6 s
    src = [tc_to_frames(x) for x in ev[0].split()[-4:-2]]
    assert src == [int(0.6 * 25), int(0.6 * 25) + 4 * 25]
    assert "* FROM CLIP NAME: serre-kays.mp4" in edl and "AUDIO" in ev[3]


def test_fcpxml_is_well_formed_consistent_and_references_exist():
    xml = TL.to_fcpxml(SHOTS, CAMS, {"name": "mix.wav", "path": "/tmp/mix.wav", "duration": 400.0}, 25.0, 1920, 1080, "Épisode 12")
    root = ET.fromstring(xml.split("\n", 2)[2])
    assert root.tag == "fcpxml" and root.get("version") == "1.9"
    ids = {a.get("id") for a in root.iter("asset")}
    clips = list(root.find(".//spine"))
    assert len(clips) == 3 and all(c.get("ref") in ids for c in clips)
    f = lambda s: eval(s[:-1]) if "/" in s else float(s[:-1])
    offs = [f(c.get("offset")) for c in clips]; durs = [f(c.get("duration")) for c in clips]
    assert offs[0] == 0 and all(abs(o + d - n) < 1e-9 for o, d, n in zip(offs, durs, offs[1:]))
    assert abs(f(root.find(".//sequence").get("duration")) - sum(durs)) < 1e-9 and abs(sum(durs) - 10.0) < 1e-9
    audio = clips[0].find("asset-clip")
    assert audio is not None and audio.get("lane") == "-1" and abs(f(audio.get("duration")) - 10.0) < 1e-9
    assert clips[0].find("adjust-volume").get("amount") == "-96dB"          # le son des caméras est coupé
    assert 'file:///tmp/serre-kays.mp4' in xml
    ntsc = TL.to_fcpxml(SHOTS, CAMS, {"name": "m", "path": "/tmp/m.wav", "duration": 20.0}, 29.97, 1920, 1080, "t")
    assert 'frameDuration="1001/30000s"' in ntsc
