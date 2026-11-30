"""Vumètres et détection de saturation."""
from __future__ import annotations

import time

import numpy as np

FULL_SCALE = 0.999   # au-dessus : l'échantillon est écrêté
CLIP_RUN = 3         # 3 échantillons consécutifs au plafond = saturation réelle
FLOOR_DB = -120.0


def db(x: float) -> float:
    return FLOOR_DB if x <= 1e-6 else max(FLOOR_DB, 20.0 * float(np.log10(x)))


class ChannelMeter:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._win_peak = 0.0
        self._win_sumsq = 0.0
        self._win_n = 0
        self.peak_db = FLOOR_DB
        self.rms_db = FLOOR_DB
        self.hold_db = FLOOR_DB
        self._hold_until = 0.0
        self.clip_events = 0
        self.clipped = False
        self._run = 0
        self.zero_samples = 0
        self.total_samples = 0

    def reset_clips(self) -> None:
        self.clip_events = 0
        self.clipped = False

    def process(self, x: np.ndarray) -> bool:
        """Traite un bloc mono. Renvoie True si une saturation a été détectée."""
        a = np.abs(x)
        pk = float(a.max()) if a.size else 0.0
        self._win_peak = max(self._win_peak, pk)
        self._win_sumsq += float(np.dot(x, x))
        self._win_n += x.size
        self.total_samples += x.size
        if pk == 0.0:
            self.zero_samples += x.size
        else:
            self.zero_samples = 0
        if pk < FULL_SCALE:
            self._run = 0
            return False
        m = a >= FULL_SCALE
        idx = np.flatnonzero(~m)
        if idx.size == 0:
            max_run = self._run + m.size
            self._run = max_run
        else:
            lead = self._run + int(idx[0])
            gaps = np.diff(idx) - 1
            trail = m.size - 1 - int(idx[-1])
            max_run = max(lead, int(gaps.max()) if gaps.size else 0, trail)
            self._run = trail
        if max_run >= CLIP_RUN:
            self.clip_events += 1
            self.clipped = True
            return True
        return False

    def read_window(self) -> dict:
        """Valeurs pour l'affichage depuis la dernière lecture."""
        if self._win_n:
            self.peak_db = db(self._win_peak)
            self.rms_db = db(float(np.sqrt(self._win_sumsq / self._win_n)))
        now = time.monotonic()
        if self.peak_db >= self.hold_db or now > self._hold_until:
            self.hold_db = self.peak_db
            self._hold_until = now + 1.5
        self._win_peak = 0.0
        self._win_sumsq = 0.0
        self._win_n = 0
        return {
            "peak_db": round(self.peak_db, 1),
            "rms_db": round(self.rms_db, 1),
            "hold_db": round(self.hold_db, 1),
            "clipped": self.clipped,
            "clip_events": self.clip_events,
        }
