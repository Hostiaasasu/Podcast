"""Transcription d'un épisode long : découpage aux silences, reprise, attribution des locuteurs."""
from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Callable

import numpy as np

SR = 16000


def chunk_bounds(pcm: np.ndarray, total_s: float, target: float = 300.0, search: float = 20.0) -> list[tuple[float, float]]:
    """Coupe tous les ~`target` s, au point le plus silencieux dans ±`search` s."""
    bounds, start = [], 0.0
    hop = SR // 100
    while total_s - start > target + search:
        goal = start + target
        a, b = int((goal - search) * SR), int(min(total_s, goal + search) * SR)
        seg = pcm[a:b].astype(np.float32) / 32768.0
        n = len(seg) // hop
        if n < 60:
            cut = goal
        else:
            e = np.sqrt((seg[: n * hop].reshape(n, hop) ** 2).mean(1))
            w = np.convolve(e, np.ones(50) / 50, mode="valid")      # fenêtres de 0,5 s
            cut = (a / SR) + (int(np.argmin(w)) + 25) / 100
        bounds.append((start, cut))
        start = cut
    bounds.append((start, total_s))
    return bounds


def _write_chunk(pcm: np.ndarray, a: float, b: float, path: Path) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(np.ascontiguousarray(pcm[int(a * SR): int(b * SR)]).tobytes())


def transcribe_chunks(pcm_path: Path, total_s: float, work: Path, transcriber, language: str, prompt: str,
                      signature: str, progress: Callable[[float, str], None], check: Callable[[], None]) -> list[dict]:
    """Reprenable : chaque morceau terminé est enregistré ; un nouveau lancement saute ceux déjà faits."""
    pcm = np.memmap(pcm_path, dtype="<i2", mode="r")
    bounds = chunk_bounds(pcm, total_s)
    cdir = work / "chunks"
    cdir.mkdir(parents=True, exist_ok=True)
    man = cdir / "manifest.json"
    if man.exists():
        try:
            if json.loads(man.read_text())["signature"] != signature:
                for f in cdir.glob("c*.json"):
                    f.unlink()
        except (OSError, ValueError, KeyError):
            pass
    man.write_text(json.dumps({"signature": signature, "bounds": bounds}))
    words: list[dict] = []
    for i, (a, b) in enumerate(bounds):
        check()
        f = cdir / f"c{i:03d}.json"
        if f.exists():
            ws = json.loads(f.read_text())
            progress((i + 1) / len(bounds), f"Transcription : morceau {i + 1}/{len(bounds)} (déjà fait)")
        else:
            progress(i / len(bounds), f"Transcription : morceau {i + 1}/{len(bounds)}")
            tmp = cdir / f"tmp{i:03d}.wav"
            _write_chunk(pcm, a, b, tmp)
            try:
                raw = transcriber.transcribe(str(tmp), language, prompt)
            finally:
                tmp.unlink(missing_ok=True)
            ws = [{**w, "start": round(w["start"] + a, 3), "end": round(w["end"] + a, 3)} for w in raw]
            f.with_suffix(".tmp").write_text(json.dumps(ws))
            f.with_suffix(".tmp").replace(f)
            progress((i + 1) / len(bounds), f"Transcription : morceau {i + 1}/{len(bounds)}")
        words += ws
    del pcm
    return words


# ------------------------------------------------------------------ locuteurs
def normalise_env(env: np.ndarray) -> np.ndarray:
    ref = float(np.percentile(env, 95)) if env.size else 1.0
    return env / (ref + 1e-9)


def attribute_speakers(words: list[dict], envs: dict[str, np.ndarray], hop: float = 0.01,
                       overlap_db: float = 3.0, silent: float = 0.03) -> tuple[list[dict], dict]:
    """Un locuteur par mot = micro dominant sur la durée du mot (niveaux normalisés par piste).

    Retire aussi les « mots » prononcés dans le silence (hallucinations de Whisper).
    """
    labels = list(envs)
    norm = {k: normalise_env(v) for k, v in envs.items()}
    out, dropped, overlaps = [], 0, 0
    for w in words:
        a, b = int(w["start"] / hop), max(int(w["end"] / hop), int(w["start"] / hop) + 1)
        e = {k: float(np.mean(v[a:b] ** 2)) if a < len(v) else 0.0 for k, v in norm.items()}
        if max(np.sqrt(list(e.values()))) < silent:
            dropped += 1
            continue
        best = max(e, key=e.get)
        second = sorted(e.values())[-2] if len(e) > 1 else 0.0
        margin = 10 * np.log10((e[best] + 1e-12) / (second + 1e-12)) if len(e) > 1 else 99.0
        nw = dict(w, spk=best)
        if margin < overlap_db:
            nw["ov"] = True
            overlaps += 1
        out.append(nw)
    return out, {"dropped_silent": dropped, "overlaps": overlaps, "speakers": labels}
