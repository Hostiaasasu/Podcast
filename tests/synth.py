from pathlib import Path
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


def write_wav16(path, x, sr=48000):  # noqa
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


def talk(seconds, sr=48000, seed=0):
    """Voix synthétique sans trou interne (modulation de type syllabes)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(round(seconds * sr))) / sr
    env = 0.5 + 0.5 * np.abs(np.sin(2 * np.pi * 3.1 * t))
    fade = np.minimum(1, np.minimum(t, seconds - t) / 0.03)
    return (rng.standard_normal(len(t)) * 0.12 * env * fade).astype(np.float32)


def rush_script(seconds_of=((0.5, 3.5), (5.1, 9.1), (11.1, 14.1), (15.5, 19.5), (21.7, 25.5), (26.9, 29.5)), total=30.0, sr=48000):
    """Audio d'un rush : de la parole, entrecoupée de vrais silences. Renvoie (audio, masque_parole_par_échantillon)."""
    n = int(total * sr)
    a = np.zeros(n, np.float32)
    mask = np.zeros(n, bool)
    for i, (s, e) in enumerate(seconds_of):
        i0, i1 = int(round(s * sr)), int(round(e * sr))
        a[i0:i1] = talk((i1 - i0) / sr, sr, seed=10 + i)
        mask[i0:i1] = True
    a += (np.random.default_rng(99).standard_normal(n) * 0.001).astype(np.float32)
    return a, mask


def make_rush_video(path, audio, mask, seconds, size=(1280, 720), fps=25, sway=300, sr=48000):
    """Vidéo 'tête parlante' : l'astronaute (visage réel) se balance ; un carré vert s'allume quand la voix parle."""
    import subprocess

    import cv2
    from skimage import data
    from podstudio import media
    w, h = size
    face = cv2.resize(data.astronaut(), (768, 768))
    import tempfile
    tmpwav = Path(tempfile.mkdtemp()) / "rush-audio.wav"
    write_wav16(str(tmpwav), audio, sr)
    cmd = [media.ffmpeg_exe(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
           "-i", "-", "-i", str(tmpwav), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-shortest", str(path)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    bg = np.full((h, w, 3), 70, np.uint8)
    for i in range(int(seconds * fps)):
        t = i / fps
        cx = int(w / 2 + sway * np.sin(2 * np.pi * t / 12.0))
        f = bg.copy()
        x0 = max(0, min(w - 768, cx - 384))
        y0 = h - 768 + 40
        f[max(0, y0):min(h, y0 + 768), x0:x0 + 768] = face[max(0, -y0):max(0, -y0) + min(h, y0 + 768) - max(0, y0)]
        if mask[min(len(mask) - 1, int(t * sr))]:
            sx = max(0, min(w - 120, cx - 60))
            f[330:450, sx:sx + 120] = (0, 255, 0)      # vert pur (absent de la photo), sur la poitrine : hors zone des sous-titres
        p.stdin.write(f.tobytes())
    p.stdin.close()
    p.wait()


def voice(intervals, total, sr=48000, seed=0):
    """Une voix qui parle uniquement dans les intervalles donnés (secondes)."""
    a = np.zeros(int(round(total * sr)), np.float32)
    for i, (s, e) in enumerate(intervals):
        i0, i1 = int(round(s * sr)), int(round(e * sr))
        a[i0:i1] = talk((i1 - i0) / sr, sr, seed=seed + i)
    return a


def make_cam_video(path, audio, duration, color, speaking, off, sc, size=(640, 360), fps=25, sr=48000, box=(20, 20, 80, 80)):
    """Caméra synthétique : fond de couleur, carré blanc quand quelqu'un parle (en temps VRAI -> temps caméra)."""
    import subprocess
    import tempfile
    from podstudio import media
    tmpwav = Path(tempfile.mkdtemp()) / "cam-audio.wav"          # hors du dossier importé (sinon pris pour un micro)
    write_wav16(str(tmpwav), audio, sr)
    en = "+".join(f"between(t,{off + sc * s:.4f},{off + sc * e:.4f})" for s, e in speaking)
    vf = f"drawbox=x={box[0]}:y={box[1]}:w={box[2]}:h={box[3]}:color=white:t=fill:enable='{en}'"
    cmd = [media.ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s={size[0]}x{size[1]}:r={fps}:d={duration}",
           "-i", str(tmpwav), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-shortest", str(path)]
    subprocess.run(cmd, check=True)
