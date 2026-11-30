"""Écriture WAV 24 bits « à l'épreuve des plantages ».

L'en-tête WAV est rafraîchi régulièrement : si l'appli ou le Mac plante, le
fichier reste lisible, et `repair_wav` remet l'en-tête d'aplomb.
"""
from __future__ import annotations

import os
import struct
from pathlib import Path

import numpy as np

HEADER_SIZE = 44
MAX_DATA = 0xFFFFFFFF - 36 - 4096  # limite du format WAV classique (~4 Go)


class WavTooLarge(Exception):
    pass


def _header(samplerate: int, channels: int, bits: int, data_size: int) -> bytes:
    block = channels * bits // 8
    return (
        b"RIFF" + struct.pack("<I", 36 + data_size) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, samplerate,
                                samplerate * block, block, bits)
        + b"data" + struct.pack("<I", data_size)
    )


def float_to_pcm24(x: np.ndarray) -> bytes:
    """float32 [-1, 1] -> octets PCM 24 bits little-endian."""
    i32 = np.rint(np.clip(x, -1.0, 1.0) * 8388607.0).astype("<i4")
    return i32.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


class WavWriter24:
    """Fichier WAV mono, 24 bits, écrit en continu."""

    def __init__(self, path: Path, samplerate: int = 48000, gain: float = 1.0):
        self.path = Path(path)
        self.samplerate = samplerate
        self.gain = gain
        self.frames = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.path, "wb")
        self._f.write(_header(samplerate, 1, 24, 0))
        self._f.flush()

    def write(self, block: np.ndarray) -> None:
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        if (self.frames + block.size) * 3 > MAX_DATA:
            raise WavTooLarge(str(self.path))
        if self.gain != 1.0:
            block = block * self.gain
        self._f.write(float_to_pcm24(block))
        self.frames += block.size

    def update_header(self, sync: bool = False) -> None:
        data = self.frames * 3
        pos = self._f.tell()
        self._f.seek(4)
        self._f.write(struct.pack("<I", 36 + data))
        self._f.seek(40)
        self._f.write(struct.pack("<I", data))
        self._f.seek(pos)
        self._f.flush()
        if sync:
            os.fsync(self._f.fileno())

    def close(self) -> None:
        if self._f.closed:
            return
        self.update_header(sync=True)
        self._f.close()


def repair_wav(path: Path) -> int:
    """Remet l'en-tête d'un WAV 24 bits mono d'aplomb. Renvoie le nombre d'échantillons."""
    path = Path(path)
    size = path.stat().st_size
    if size < HEADER_SIZE:
        raise ValueError(f"Fichier trop court pour être un WAV : {path.name}")
    with open(path, "r+b") as f:
        head = f.read(HEADER_SIZE)
        if head[:4] != b"RIFF" or head[36:40] != b"data":
            raise ValueError(f"Format WAV inattendu : {path.name}")
        frames = (size - HEADER_SIZE) // 3
        data = frames * 3
        f.truncate(HEADER_SIZE + data)  # retire un éventuel échantillon incomplet
        f.seek(4)
        f.write(struct.pack("<I", 36 + data))
        f.seek(40)
        f.write(struct.pack("<I", data))
        f.flush()
        os.fsync(f.fileno())
    return frames
