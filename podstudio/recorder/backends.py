"""Accès à la carte son. `sounddevice` (réel) ou `FakeBackend` (tests, démo sans matériel)."""
from __future__ import annotations

import threading
import time

import numpy as np


class BackendUnavailable(Exception):
    pass


class SoundDeviceBackend:
    name = "sounddevice"

    def __init__(self) -> None:
        try:
            import sounddevice as sd
        except (ImportError, OSError) as e:  # PortAudio absent
            raise BackendUnavailable(
                f"Le module audio (PortAudio) est introuvable : {e}. Relance install.sh."
            )
        self.sd = sd

    def list_inputs(self) -> list[dict]:
        out = []
        for i, d in enumerate(self.sd.query_devices()):
            if d["max_input_channels"] > 0:
                out.append({"id": i, "name": d["name"], "max_input_channels": d["max_input_channels"],
                            "default_samplerate": d["default_samplerate"]})
        return out

    def list_outputs(self) -> list[dict]:
        out = []
        for i, d in enumerate(self.sd.query_devices()):
            if d["max_output_channels"] > 0:
                out.append({"id": i, "name": d["name"], "max_output_channels": d["max_output_channels"]})
        return out

    def default_output_id(self):
        """Préfère les haut-parleurs du Mac : le bip doit être capté par les micros."""
        for d in self.list_outputs():
            n = d["name"].lower()
            if any(k in n for k in ("macbook", "built-in", "intégré", "haut-parleur", "imac", "mac mini", "mac studio")):
                return d["id"]
        try:
            return self.sd.default.device[1] if self.sd.default.device[1] >= 0 else None
        except Exception:
            return None

    def open_input(self, device_id, channels, samplerate, blocksize, callback):
        return self.sd.InputStream(device=device_id, channels=channels, samplerate=samplerate,
                                   blocksize=blocksize, dtype="float32", latency="high",
                                   callback=callback)

    def play(self, samples: np.ndarray, samplerate: int, device_id=None) -> None:
        stereo = np.column_stack([samples, samples]).astype(np.float32)
        self.sd.play(stereo, samplerate, device=device_id)


class FakeStream:
    """Flux simulé : voix en alternance sur 2 micros, un peu de diaphonie et de bruit."""

    def __init__(self, backend, channels, samplerate, blocksize, callback):
        self.b, self.channels, self.sr, self.bs, self.cb = backend, channels, samplerate, blocksize, callback
        self.frame = 0
        self._thread = None
        self._stop = threading.Event()
        self.rng = np.random.default_rng(1)

    def _block(self, n: int) -> np.ndarray:
        b = self.b
        t = (np.arange(n) + self.frame) / self.sr
        out = np.zeros((n, self.channels), dtype=np.float32)
        if not b.silent:
            voices = []
            for c in range(self.channels):
                env = np.clip(np.sin(2 * np.pi * 0.25 * t + np.pi * c) * 3, 0, 1)
                v = (np.sin(2 * np.pi * 140 * (c + 1) * t) + 0.5 * np.sin(2 * np.pi * 280 * (c + 1) * t)
                     + 0.1 * self.rng.standard_normal(n)) * 0.2 * env
                voices.append(v)
            for c in range(self.channels):
                sig = voices[c] + 0.12 * sum(v for k, v in enumerate(voices) if k != c) \
                    + 3e-4 * self.rng.standard_normal(n)
                if b.clip_after_s is not None and (self.frame / self.sr) >= b.clip_after_s and c == 0:
                    sig = sig * 8
                out[:, c] = np.clip(sig, -1.0, 1.0)
            if b.impulse_frame is not None and self.frame <= b.impulse_frame < self.frame + n:
                out[b.impulse_frame - self.frame, :] = 0.9
        self.frame += n
        return out

    def pump(self, seconds: float) -> None:
        """Mode manuel (tests) : produit `seconds` de son tout de suite."""
        total = int(seconds * self.sr)
        done = 0
        while done < total:
            n = min(self.bs, total - done)
            self.cb(self._block(n), n, None, None)
            done += n

    def start(self) -> None:
        if self.b.manual:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        nxt = time.monotonic()
        while not self._stop.is_set():
            self.cb(self._block(self.bs), self.bs, None, None)
            nxt += self.bs / self.sr
            time.sleep(max(0.0, nxt - time.monotonic()))

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)

    def close(self) -> None:
        self.stop()


class FakeBackend:
    name = "fake"

    def __init__(self, manual=False, impulse_frame=None, clip_after_s=None, silent=False, n_inputs=2):
        self.manual, self.impulse_frame, self.clip_after_s, self.silent = manual, impulse_frame, clip_after_s, silent
        self.n_inputs = n_inputs
        self.streams: list[FakeStream] = []
        self.played: list[tuple] = []

    def list_inputs(self):
        return [{"id": 0, "name": "Interface simulée (démo, sans micro)", "max_input_channels": self.n_inputs,
                 "default_samplerate": 48000.0}]

    def list_outputs(self):
        return [{"id": 0, "name": "Haut-parleurs simulés", "max_output_channels": 2}]

    def default_output_id(self):
        return 0

    def open_input(self, device_id, channels, samplerate, blocksize, callback):
        s = FakeStream(self, channels, samplerate, blocksize, callback)
        self.streams.append(s)
        return s

    def play(self, samples, samplerate, device_id=None):
        self.played.append((len(samples), samplerate, device_id))


def get_backend(fake: bool = False):
    return FakeBackend() if fake else SoundDeviceBackend()
