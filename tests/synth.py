"""Audio synthétique « type parole » pour tester synchro et transcription."""
import numpy as np

from podstudio.audio.wav import WavWriter24


def speech_like(seconds, sr=48000, seed=0, talk=0.6):
    rng = np.random.default_rng(seed)
    n100 = int(seconds * 100)
    env = np.zeros(n100)
    i = 0
    on = True
    while i < n100:
        L = int(rng.exponential(60 if on else 40)) + 10
        env[i:i + L] = 1.0 if on else 0.0
        i += L
        on = not on
    env = np.convolve(env, np.ones(5) / 5, mode="same")
    env = np.repeat(env, sr // 100)[: int(seconds * sr)]
    return (rng.standard_normal(len(env)) * 0.15 * env).astype(np.float32)


def warp(ref, offset, scale, sr=48000, noise=0.002, gain=0.4, seed=1, extra=0.0):
    """Signal caméra : cam(tc) = ref((tc - offset)/scale), + bruit de salle."""
    n = int((len(ref) / sr) * scale + offset + extra) * sr
    tc = np.arange(n) / sr
    src = (tc - offset) / scale * sr
    cam = np.interp(src, np.arange(len(ref)), ref, left=0.0, right=0.0) * gain
    rng = np.random.default_rng(seed)
    return (cam + rng.standard_normal(n) * noise).astype(np.float32)


def write_wav24(path, x, sr=48000):
    w = WavWriter24(path, sr)
    for i in range(0, len(x), 48000):
        w.write(x[i:i + 48000])
    w.close()


def write_wav16(path, x, sr=48000):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def dialogue(seconds=60, sr=48000, seed=0, turn=4.0, pause=0.8, gain_b=0.35, bleed=0.1, noise=0.002, hum=0.003):
    """Deux micros, deux voix en alternance. Renvoie (mic_a, mic_b, masque_a, masque_b)."""
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    va, vb = speech_like(seconds, sr, seed + 1), speech_like(seconds, sr, seed + 2)
    ma, mb = np.zeros(n, bool), np.zeros(n, bool)
    t, who = 0.5, 0
    while t < seconds:
        seg = turn + rng.uniform(-1, 1)
        a, b = int(t * sr), min(n, int((t + seg) * sr))
        (ma if who == 0 else mb)[a:b] = True
        t += seg + pause
        who ^= 1
    a_dir, b_dir = va * ma, vb * mb
    tt = np.arange(n) / sr
    parasite = hum * np.sin(2 * np.pi * 50 * tt) + 0.02 * np.sin(2 * np.pi * 25 * tt)
    mic_a = a_dir + bleed * b_dir * gain_b + parasite + noise * rng.standard_normal(n)
    mic_b = gain_b * b_dir + bleed * a_dir + 0.5 * parasite + noise * rng.standard_normal(n)
    return mic_a.astype(np.float32), mic_b.astype(np.float32), ma, mb
