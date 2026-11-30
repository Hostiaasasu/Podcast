import subprocess

import numpy as np
import pytest

from podstudio import media
from podstudio.audio.beep import make_beep
from podstudio.sync import detect_beeps, estimate_sync, gcc_phat
from synth import speech_like, warp, write_wav16, write_wav24

SR = 48000


def run_sync(tmp_path, offset, scale, seconds=240, ref_sig=None, cam_sig=None):
    ref = speech_like(seconds) if ref_sig is None else ref_sig
    cam = warp(ref, offset, scale) if cam_sig is None else cam_sig
    write_wav24(tmp_path / "ref.wav", ref)
    write_wav16(tmp_path / "cam.wav", cam)
    ref_p, cam_p = [str(tmp_path / "ref.wav")], str(tmp_path / "cam.wav")
    e_ref, e_cam = media.envelope(ref_p), media.envelope(cam_p)
    return estimate_sync(cam_p, ref_p, e_cam, e_ref, len(ref) / SR), ref_p, cam_p


@pytest.mark.parametrize("offset,scale", [(7.37, 1 + 120e-6), (0.9, 1 - 80e-6), (23.0, 1.0)])
def test_offset_and_drift_recovered(tmp_path, offset, scale):
    r, *_ = run_sync(tmp_path, offset, scale)
    assert r.ok, r.message
    assert abs(r.offset_s - offset) < 0.005, r.to_dict()
    # ce qui compte : l'erreur d'alignement à la fin du segment mesuré
    end = 235.0
    assert abs(r.cam_time(end) - (offset + scale * end)) < 0.004, r.to_dict()
    assert r.residual_ms < 5


def test_long_episode_drift_stays_under_5ms_at_the_end(tmp_path):
    off, sc = 3.1, 1 + 100e-6          # 100 ppm = 90 ms de dérive sur 15 min
    r, *_ = run_sync(tmp_path, off, sc, seconds=900)
    assert r.ok, r.message
    for t in (10.0, 450.0, 890.0):
        assert abs(r.cam_time(t) - (off + sc * t)) < 0.005, (t, r.to_dict())


@pytest.mark.parametrize("off,sc", [(7.37, 1 + 150e-6), (-2.5, 1 - 100e-6), (0.0, 1.0)])
def test_audio_filter_realigns_within_2ms(tmp_path, off, sc):
    from podstudio.sync import SyncResult
    ref = speech_like(120, seed=21)
    cam = warp(ref, off, sc) if off >= 0 else None
    r = SyncResult(offset_s=off, scale=sc, ok=True)
    write_wav16(tmp_path / "in.wav", ref)
    out = tmp_path / "aligned.wav"
    subprocess.run([media.ffmpeg_exe(), "-y", "-v", "error", "-i", str(tmp_path / "in.wav"),
                    "-af", r.audio_filter(), "-ar", "48000", "-ac", "1", str(out)], check=True)
    al = media.decode_pcm(str(out), 8000)
    src = media.decode_pcm(str(tmp_path / "in.wav"), 8000)
    # vérité : sortie(tc) = entrée((tc - off)/sc). On compare à 3 instants (début, milieu, fin).
    for tc in (max(4.0, off + 4.0), 60.0, 112.0):
        tr = (tc - off) / sc
        a = src[int(tr * 8000): int((tr + 3) * 8000)]
        seg = al[int((tc - 0.5) * 8000): int((tc + 3.5) * 8000)]
        k, q = gcc_phat(seg, a, 8000, 8000)
        assert abs((k - 0.5 * 8000) / 8000) < 0.002, (tc, (k - 4000) / 8000)


def test_unrelated_audio_is_not_trusted(tmp_path):
    ref = speech_like(120, seed=3)
    other = speech_like(130, seed=99)
    r, *_ = run_sync(tmp_path, 0, 1, ref_sig=ref, cam_sig=other)
    assert not r.ok
    assert r.message


def test_beep_fallback_when_camera_sound_is_unrelated(tmp_path):
    ref = speech_like(120, seed=4)
    beep = make_beep(SR)
    ref[SR:SR + len(beep)] += beep * 0.5
    end = len(ref) - 5 * SR
    ref[end:end + len(beep)] += beep * 0.5
    off, sc = 4.2, 1 + 100e-6
    cam = warp(ref, off, sc, noise=0.01)
    # le son de la salle est différent (autre bruit) mais les bips y sont
    other = speech_like(len(cam) / SR, seed=77) * 0.3
    for t in (1.0, end / SR):
        tc = off + sc * t
        i = int(tc * SR)
        other[i:i + len(beep)] += beep * 0.2
    r, *_ = run_sync(tmp_path, off, sc, ref_sig=ref, cam_sig=other)
    assert r.method == "beeps" and r.ok, r.to_dict()
    assert abs(r.offset_s - off) < 0.002 and abs(r.scale - sc) < 3e-5, r.to_dict()


def test_beep_detector_ignores_speech_like_noise():
    assert detect_beeps(speech_like(30, sr=8000, seed=5), 8000) == []
