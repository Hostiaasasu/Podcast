"""Bip de synchronisation : 3 × 1 kHz, 150 ms, séparés de 150 ms.

La phase 2 le retrouve automatiquement dans les WAV et dans le son des caméras.
"""
from __future__ import annotations

import numpy as np

BEEP_FREQ = 1000.0
BEEP_TONE_S = 0.15
BEEP_GAP_S = 0.15
BEEP_COUNT = 3
BEEP_DURATION = BEEP_COUNT * BEEP_TONE_S + (BEEP_COUNT - 1) * BEEP_GAP_S


def make_beep(samplerate: int = 48000, amplitude: float = 0.8) -> np.ndarray:
    n = int(BEEP_TONE_S * samplerate)
    t = np.arange(n) / samplerate
    tone = np.sin(2 * np.pi * BEEP_FREQ * t)
    fade = int(0.01 * samplerate)
    env = np.ones(n)
    env[:fade] = np.linspace(0, 1, fade)
    env[-fade:] = np.linspace(1, 0, fade)
    tone = (tone * env * amplitude).astype(np.float32)
    gap = np.zeros(int(BEEP_GAP_S * samplerate), dtype=np.float32)
    parts = []
    for i in range(BEEP_COUNT):
        parts.append(tone)
        if i < BEEP_COUNT - 1:
            parts.append(gap)
    return np.concatenate(parts)
