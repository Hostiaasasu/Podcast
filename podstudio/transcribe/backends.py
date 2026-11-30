"""Moteurs de transcription : MLX (Apple Silicon), faster-whisper (CPU), factice (tests)."""
from __future__ import annotations

import numpy as np

from ..media import MediaError, decode_pcm

MLX_REPOS = {
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "medium": "mlx-community/whisper-medium-mlx",
    "small": "mlx-community/whisper-small-mlx",
}


class MlxTranscriber:
    def __init__(self, model: str):
        try:
            import mlx_whisper  # noqa: F401
        except ImportError as e:
            raise MediaError(f"Le moteur de transcription MLX n'est pas installé ({e}). Relance install.sh.")
        self.model = model
        self.repo = MLX_REPOS.get(model, model)
        self.name = f"mlx/{model}"

    def transcribe(self, path: str, language: str, prompt: str | None) -> list[dict]:
        import mlx_whisper
        try:
            res = mlx_whisper.transcribe(path, path_or_hf_repo=self.repo, language=language,
                                         word_timestamps=True, initial_prompt=prompt or None,
                                         condition_on_previous_text=False, verbose=None)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "connection" in msg.lower() or "resolve" in msg.lower() or "offline" in msg.lower():
                raise MediaError("Le modèle de transcription n'est pas encore téléchargé et internet est "
                                 "indisponible. Connecte-toi une fois : il sera ensuite gardé en local.")
            if "memory" in msg.lower():
                raise MediaError("Mémoire insuffisante pour ce modèle. Ferme d'autres applications ou "
                                 "choisis un modèle plus petit.")
            raise
        words = []
        for seg in res.get("segments", []):
            for w in seg.get("words", []):
                words.append({"w": w["word"].strip(), "start": float(w["start"]), "end": float(w["end"]),
                              "p": float(w.get("probability", 1.0))})
        return [w for w in words if w["w"]]


class FasterWhisperTranscriber:
    def __init__(self, model: str):
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise MediaError(f"Le moteur de transcription (faster-whisper) n'est pas installé ({e}). Relance install.sh.")
        self.name = f"faster-whisper/{model}"
        self._model = WhisperModel(model, device="cpu", compute_type="int8")

    def transcribe(self, path: str, language: str, prompt: str | None) -> list[dict]:
        segs, _ = self._model.transcribe(path, language=language, word_timestamps=True, vad_filter=True,
                                         initial_prompt=prompt or None, condition_on_previous_text=False)
        out = []
        for s in segs:
            for w in s.words or []:
                if w.word.strip():
                    out.append({"w": w.word.strip(), "start": float(w.start), "end": float(w.end),
                                "p": float(w.probability)})
        return out


class FakeTranscriber:
    """Transcripteur déterministe pour les tests : un mot toutes les 0,4 s là où il y a de la voix."""
    VOCAB = ["bonjour", "hostia", "gère", "la", "conciergerie", "airbnb", "des", "logements", "à", "lyon",
             "et", "le", "marché", "change", "vite", "merci"]

    def __init__(self, model: str = "fake", fail_after: int | None = None):
        self.name = f"fake/{model}"
        self.calls = 0
        self.fail_after = fail_after

    def transcribe(self, path: str, language: str, prompt: str | None) -> list[dict]:
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("plantage simulé")
        x = decode_pcm(path, 16000)
        hop = 160
        n = len(x) // hop
        env = np.sqrt((x[: n * hop].reshape(n, hop) ** 2).mean(1))
        thr = max(0.2 * np.percentile(env, 95), 1e-4)
        voiced = env > thr
        words, i, k = [], 0, 0
        while i < n:
            if not voiced[i]:
                i += 1
                continue
            j = i
            while j < n and (voiced[j] or voiced[j:j + 30].any()):
                j += 1
            t = i / 100
            while t + 0.35 < j / 100:
                words.append({"w": self.VOCAB[k % len(self.VOCAB)], "start": round(t, 3),
                              "end": round(t + 0.35, 3), "p": 0.95})
                t += 0.4
                k += 1
            i = j
        return words


def make_transcriber(profile) -> object:
    if profile.whisper_backend == "mlx":
        try:
            return MlxTranscriber(profile.whisper_model)
        except MediaError:
            return FasterWhisperTranscriber(profile.whisper_model)
    return FasterWhisperTranscriber(profile.whisper_model)
