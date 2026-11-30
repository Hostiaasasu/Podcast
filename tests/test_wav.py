import wave

import numpy as np

from podstudio.audio.wav import WavWriter24, repair_wav


def read24(path):
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 3 and w.getframerate() == 48000 and w.getnchannels() == 1
        raw = w.readframes(w.getnframes())
    b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
    v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    v = np.where(v >= 1 << 23, v - (1 << 24), v)
    return v / 8388607.0


def test_roundtrip_24bit(tmp_path):
    t = np.arange(48000) / 48000
    x = (0.7 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    w = WavWriter24(tmp_path / "a.wav")
    w.write(x)
    w.close()
    y = read24(tmp_path / "a.wav")
    assert len(y) == 48000
    assert np.max(np.abs(y - x)) < 2e-7


def test_crash_then_repair(tmp_path):
    w = WavWriter24(tmp_path / "c.wav")
    w.write(np.zeros(48000, dtype=np.float32) + 0.1)
    w.update_header()
    w.write(np.zeros(24000, dtype=np.float32) + 0.1)  # écrit après le dernier en-tête
    w._f.flush()
    data = (tmp_path / "c.wav").read_bytes()
    crashed = tmp_path / "crashed.wav"
    crashed.write_bytes(data + b"\x01")  # + un octet incomplet, comme une coupure brutale
    n = repair_wav(crashed)
    assert n == 72000
    assert len(read24(crashed)) == 72000
