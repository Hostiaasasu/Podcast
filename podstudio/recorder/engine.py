"""Moteur d'enregistrement : un seul flux audio, N fichiers WAV parfaitement synchronisés.

Le callback audio ne fait que copier les données dans une file ; un thread
dédié écrit sur disque, calcule les vumètres et surveille l'espace disque.
"""
from __future__ import annotations

import queue
import shutil
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from ..audio.beep import BEEP_DURATION, make_beep
from ..audio.levels import ChannelMeter, db
from ..audio.wav import WavTooLarge, WavWriter24
from ..project import ProjectStore
from ..util import now_iso, slugify

SAMPLERATE = 48000
BLOCK = 1024
BYTES_PER_SEC_PER_FILE = SAMPLERATE * 3
MIN_FREE_START = 2 * 1024**3        # on refuse de démarrer sous 2 Go
WARN_FREE = 5 * 1024**3
STOP_FREE = 300 * 1024**2           # arrêt propre sous 300 Mo
MAX_RECORD_S = 7 * 3600             # limite du format WAV (~4 Go par fichier)
HEADER_EVERY_S = 2.0
META_EVERY_S = 10.0


class RecorderError(Exception):
    """Erreur affichable telle quelle à l'utilisateur (français)."""


class _Measure:
    def __init__(self, n: int, frames: int):
        self.target = frames
        self.n = 0
        self.peaks = [0.0] * n
        self.sumsq = [0.0] * n
        self.block_rms: list[list[float]] = [[] for _ in range(n)]
        self.zero = [True] * n
        self.done = threading.Event()

    def add(self, block: np.ndarray) -> None:
        for c in range(block.shape[1]):
            x = block[:, c]
            pk = float(np.abs(x).max())
            self.peaks[c] = max(self.peaks[c], pk)
            ss = float(np.dot(x, x))
            self.sumsq[c] += ss
            self.block_rms[c].append(db(float(np.sqrt(ss / x.size))))
            if pk > 0.0:
                self.zero[c] = False
        self.n += block.shape[0]
        if self.n >= self.target:
            self.done.set()

    def result(self) -> dict:
        chans = []
        for c in range(len(self.peaks)):
            rms = db(float(np.sqrt(self.sumsq[c] / max(self.n, 1))))
            p90 = float(np.percentile(self.block_rms[c], 90)) if self.block_rms[c] else -120.0
            chans.append({"peak_db": round(db(self.peaks[c]), 1), "rms_db": round(rms, 1),
                          "p90_db": round(p90, 1), "zero": self.zero[c]})
        return {"channels": chans, "seconds": round(self.n / SAMPLERATE, 2)}


class _Rec:
    def __init__(self, pid, take_id, directory, writers, safety_writers):
        self.pid, self.take_id, self.dir = pid, take_id, directory
        self.writers = writers
        self.safety_writers = safety_writers
        self.frames = 0
        self.next_header = HEADER_EVERY_S * SAMPLERATE
        self.next_meta = META_EVERY_S * SAMPLERATE
        self.markers: dict = {}
        self.clips_start = 0


class Engine:
    def __init__(self, backend, store: ProjectStore | None = None):
        self.backend = backend
        self.store = store
        self.state = "idle"  # idle | monitoring | recording
        self.start_beep_delay = 1.0
        self.beep_settle = BEEP_DURATION + 0.6
        self._lock = threading.RLock()
        self._q: queue.Queue = queue.Queue(maxsize=4000)  # ~85 s de tampon
        self._stream = None
        self._device_name = ""
        self._device_id = None
        self._cols: list[int] = []
        self._labels: list[str] = []
        self._indexes: list[int] = []
        self._meters: list[ChannelMeter] = []
        self._events: deque = deque(maxlen=60)
        self._rec: _Rec | None = None
        self._measure: _Measure | None = None
        self._dropped = 0
        self._last_overflow = 0.0
        self._silent_since: float | None = None
        self._silent_warned = False
        self._free_cache = (0.0, 0)
        self._warned_disk = False
        self._worker = None
        self._stop_worker = threading.Event()
        self._test = {"silence": None, "speech": {}}
        self._last_take: dict = {}
        self._beep_output = None
        self._beep_end = False
        self._last_clip_evt: dict = {}

    # ------------------------------------------------------------ événements
    def _event(self, level: str, msg: str) -> None:
        self._events.append({"t": now_iso(), "level": level, "msg": msg})

    # ------------------------------------------------------------ ouverture
    def open(self, device_id, channels: list[dict]) -> None:
        """channels : [{"index": 0, "label": "Kays"}, ...]"""
        if self.state == "recording":
            raise RecorderError("Arrête d'abord l'enregistrement avant de changer de matériel.")
        if not channels:
            raise RecorderError("Coche au moins une entrée de la carte son.")
        labels = [(c.get("label") or f"Micro {c['index'] + 1}").strip() for c in channels]
        if len({slugify(l) for l in labels}) != len(labels):
            raise RecorderError("Deux entrées ont le même nom. Donne un nom différent à chaque micro.")
        info = next((d for d in self.backend.list_inputs() if d["id"] == device_id), None)
        if info is None:
            raise RecorderError("Carte son introuvable. Est-elle bien branchée ? Clique sur « Actualiser ».")
        idx = [int(c["index"]) for c in channels]
        if max(idx) >= info["max_input_channels"] or min(idx) < 0:
            raise RecorderError(f"Cette carte son n'a que {info['max_input_channels']} entrée(s).")
        self.close()
        self._cols = idx
        self._indexes = idx
        self._labels = labels
        self._meters = [ChannelMeter() for _ in idx]
        self._device_id = device_id
        self._device_name = info["name"]
        self._silent_since = None
        self._silent_warned = False
        self._test = {"silence": None, "speech": {}}
        try:
            self._stream = self.backend.open_input(device_id, max(idx) + 1, SAMPLERATE, BLOCK, self._callback)
            self._stream.start()
        except Exception as e:  # noqa: BLE001 - message utilisateur
            self._stream = None
            msg = str(e)
            if "sample rate" in msg.lower():
                raise RecorderError("La carte son n'accepte pas 48 kHz. Règle-la sur 48 000 Hz dans "
                                    "« Configuration audio et MIDI » (macOS).")
            raise RecorderError(f"Impossible d'ouvrir la carte son : {msg}. Vérifie qu'elle est branchée, "
                                "qu'aucune autre application (Zoom, Logic…) ne l'utilise, et que "
                                "l'accès au micro est autorisé.")
        self._ensure_worker()
        self.state = "monitoring"
        self._event("info", f"Carte son ouverte : {self._device_name}")

    def close(self) -> None:
        if self.state == "recording":
            raise RecorderError("Arrête d'abord l'enregistrement.")
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:  # noqa: BLE001
                pass
            self._stream = None
        self.state = "idle"

    def shutdown(self) -> None:
        if self.state == "recording":
            try:
                self.stop_recording(end_beep=False)
            except RecorderError:
                pass
        self.close()
        self._stop_worker.set()

    # ------------------------------------------------------------ flux audio
    def _callback(self, indata, frames, time_info, status) -> None:
        if status and getattr(status, "input_overflow", False):
            now = time.monotonic()
            if now - self._last_overflow > 2:
                self._last_overflow = now
                self._event("warn", "Surcharge audio détectée : un petit trou est possible. "
                                    "Ferme les applications gourmandes.")
        try:
            self._q.put_nowait(np.ascontiguousarray(indata[:, self._cols], dtype=np.float32))
        except queue.Full:
            self._dropped += frames

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._stop_worker.clear()
            self._worker = threading.Thread(target=self._run_worker, name="podstudio-audio", daemon=True)
            self._worker.start()

    def drain(self, timeout: float = 10.0) -> None:
        """Attend que tout l'audio reçu soit traité (utile pour les tests)."""
        t0 = time.monotonic()
        while self._q.unfinished_tasks and time.monotonic() - t0 < timeout:
            time.sleep(0.005)

    def _run_worker(self) -> None:
        while not self._stop_worker.is_set():
            try:
                block = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._process(block)
            except Exception as e:  # noqa: BLE001
                self._event("bad", f"Erreur interne audio : {e}")
            finally:
                self._q.task_done()

    def _process(self, block: np.ndarray) -> None:
        for c, m in enumerate(self._meters):
            if m.process(block[:, c]):
                now = time.monotonic()
                if now - self._last_clip_evt.get(c, -99.0) > 3.0:  # pas de spam
                    self._last_clip_evt[c] = now
                    self._event("bad", f"SATURATION sur « {self._labels[c]} » : baisse le gain de la carte son !")
        ms = self._measure
        if ms is not None:
            ms.add(block)
        # signal nul = presque toujours un problème d'autorisation micro
        if all(m.zero_samples > 3 * SAMPLERATE for m in self._meters) and not self._silent_warned:
            self._silent_warned = True
            self._event("bad", "Aucun signal : silence absolu depuis 3 s. Vérifie l'autorisation du micro "
                               "(Réglages Système > Confidentialité > Micro > Terminal), le câble et le bouton 48V.")
        with self._lock:
            rec = self._rec
            if rec is None:
                return
            try:
                for c, w in enumerate(rec.writers):
                    w.write(block[:, c])
                if rec.safety_writers:
                    for c, w in enumerate(rec.safety_writers):
                        w.write(block[:, c])
            except WavTooLarge:
                self._event("bad", "Limite de taille de fichier atteinte : enregistrement arrêté proprement.")
                self._finish_locked("completed")
                return
            except OSError as e:
                self._event("bad", f"Erreur d'écriture disque ({e.strerror or e}) : enregistrement arrêté. "
                                   "Ce qui a déjà été écrit est conservé.")
                self._finish_locked("stopped_disk_error")
                return
            rec.frames += block.shape[0]
            if rec.frames >= rec.next_header:
                rec.next_header += HEADER_EVERY_S * SAMPLERATE
                for w in rec.writers + (rec.safety_writers or []):
                    w.update_header()
                self._check_disk_locked(rec)
            if rec.frames >= rec.next_meta:
                rec.next_meta += META_EVERY_S * SAMPLERATE
                self._save_meta_locked(rec, "recording")
            if rec.frames / SAMPLERATE >= MAX_RECORD_S:
                self._event("warn", "Durée maximale (7 h) atteinte : enregistrement arrêté.")
                self._finish_locked("completed")

    # ------------------------------------------------------------ disque
    @staticmethod
    def free_bytes(path: Path) -> int:
        p = Path(path)
        while not p.exists() and p != p.parent:
            p = p.parent
        return shutil.disk_usage(p).free

    def _check_disk_locked(self, rec: _Rec) -> None:
        free = self.free_bytes(rec.dir)
        if free < STOP_FREE:
            self._event("bad", "Disque presque plein : enregistrement arrêté proprement. Rien n'est perdu.")
            self._finish_locked("stopped_disk_full")
        elif free < WARN_FREE and not self._warned_disk:
            self._warned_disk = True
            self._event("warn", f"Espace disque faible : {free / 1024**3:.1f} Go restants.")

    def _bytes_per_sec(self, safety: bool) -> int:
        return BYTES_PER_SEC_PER_FILE * len(self._indexes) * (2 if safety else 1)

    # ------------------------------------------------------------ enregistrement
    def start_recording(self, project_id: str, safety_track=False, beep_start=True, beep_end=True,
                        beep_output=None) -> dict:
        if self.state != "monitoring":
            raise RecorderError("Ouvre d'abord la carte son (choisis le périphérique et les entrées).")
        if self.store is None:
            raise RecorderError("Aucun dossier de travail configuré.")
        try:
            take_id, directory = self.store.next_take(project_id)
        except Exception as e:  # noqa: BLE001
            raise RecorderError(str(e))
        free = self.free_bytes(directory)
        if free < MIN_FREE_START:
            raise RecorderError(f"Espace disque insuffisant : {free / 1024**3:.1f} Go libres, "
                                f"il en faut au moins {MIN_FREE_START / 1024**3:.0f}. Libère de la place "
                                "ou change le dossier de travail.")
        self._warned_disk = False
        writers, safety = [], []
        files = []
        try:
            for n, (i, label) in enumerate(zip(self._indexes, self._labels)):
                rel = f"recordings/{take_id}/ch{i + 1}_{slugify(label)}.wav"
                writers.append(WavWriter24(self.store.path(project_id) / rel, SAMPLERATE))
                f = {"index": i, "label": label, "file": rel, "safety_file": None}
                if safety_track:
                    srel = f"recordings/{take_id}/ch{i + 1}_{slugify(label)}_secu-6dB.wav"
                    safety.append(WavWriter24(self.store.path(project_id) / srel, SAMPLERATE, gain=0.5))
                    f["safety_file"] = srel
                files.append(f)
        except OSError as e:
            for w in writers + safety:
                w.close()
            raise RecorderError(f"Impossible de créer les fichiers audio ({e.strerror or e}).")
        rec = _Rec(project_id, take_id, directory, writers, safety or None)
        take = {"id": take_id, "status": "recording", "started_at": now_iso(), "ended_at": None,
                "samplerate": SAMPLERATE, "bit_depth": 24, "device": self._device_name,
                "channels": files, "markers": {}, "duration_s": 0.0, "clips": {}, "events": []}
        self.store.add_take(project_id, take)
        for m in self._meters:
            m.reset_clips()
        with self._lock:
            self._rec = rec
            self.state = "recording"
        self._beep_output = beep_output
        self._beep_end = beep_end
        self._event("info", f"Enregistrement démarré ({take_id}, {len(files)} piste(s)"
                            f"{', + sécurité -6 dB' if safety_track else ''}).")
        if beep_start:
            if self.start_beep_delay > 0:
                threading.Timer(self.start_beep_delay, self._play_beep, args=("start_beep_s",)).start()
            else:
                self._play_beep("start_beep_s")
        return {"take_id": take_id, "files": files}

    def _play_beep(self, key: str) -> None:
        rec = self._rec
        if rec is None:
            return
        offset = rec.frames / SAMPLERATE
        try:
            self.backend.play(make_beep(SAMPLERATE), SAMPLERATE, self._beep_output)
            rec.markers[key] = round(offset, 3)
        except Exception as e:  # noqa: BLE001
            self._event("warn", f"Bip de synchro impossible ({e}). Fais un clap devant les caméras.")

    def stop_recording(self, end_beep: bool | None = None) -> dict:
        rec = self._rec
        if rec is None or self.state != "recording":
            raise RecorderError("Aucun enregistrement en cours.")
        if end_beep is None:
            end_beep = getattr(self, "_beep_end", False)
        if end_beep:
            self._play_beep("end_beep_s")
            time.sleep(self.beep_settle)
        self.drain()
        with self._lock:
            if self._rec is None:  # déjà arrêté (disque plein, etc.)
                return self._last_take
            return self._finish_locked("completed")

    def _save_meta_locked(self, rec: _Rec, status: str) -> None:
        clips = {l: m.clip_events for l, m in zip(self._labels, self._meters) if m.clip_events}
        try:
            self.store.update_take(rec.pid, rec.take_id, status=status, markers=dict(rec.markers),
                                   duration_s=round(rec.frames / SAMPLERATE, 2), clips=clips,
                                   events=list(self._events)[-20:])
        except Exception:  # noqa: BLE001 - ne jamais casser l'enregistrement pour un JSON
            pass

    def _finish_locked(self, status: str) -> dict:
        rec = self._rec
        if rec is None:
            return self._last_take
        for w in rec.writers + (rec.safety_writers or []):
            try:
                w.close()
            except OSError:
                pass
        self._rec = None
        self.state = "monitoring"
        self._save_meta_locked(rec, status)
        try:
            self.store.update_take(rec.pid, rec.take_id, ended_at=now_iso())
        except Exception:  # noqa: BLE001
            pass
        self._last_take = {"take_id": rec.take_id, "status": status,
                           "duration_s": round(rec.frames / SAMPLERATE, 2), "markers": dict(rec.markers)}
        self._event("info", f"Enregistrement terminé : {self._last_take['duration_s']:.0f} s.")
        return self._last_take

    # ------------------------------------------------------------ test micro
    def measure(self, seconds: float) -> dict:
        if self.state not in ("monitoring", "recording"):
            raise RecorderError("Ouvre d'abord la carte son.")
        ms = _Measure(len(self._indexes), int(seconds * SAMPLERATE))
        self._measure = ms
        ok = ms.done.wait(timeout=seconds + 3)
        self._measure = None
        if not ok:
            raise RecorderError("Aucun son reçu de la carte son pendant la mesure.")
        return ms.result()

    def test_step(self, kind: str, mic: int | None, seconds: float) -> dict:
        res = self.measure(seconds)
        if kind == "silence":
            self._test["silence"] = res
        else:
            if mic is None or not (0 <= mic < len(self._labels)):
                raise RecorderError("Micro invalide.")
            self._test["speech"][mic] = res
        return res

    def test_report(self) -> dict:
        from .diagnostics import build_report
        if self._test["silence"] is None:
            raise RecorderError("Fais d'abord la mesure du silence.")
        return build_report(self._labels, self._test["silence"], self._test["speech"])

    def reset_test(self) -> None:
        self._test = {"silence": None, "speech": {}}

    def reset_clips(self) -> None:
        for m in self._meters:
            m.reset_clips()

    # ------------------------------------------------------------ état pour l'UI
    def snapshot(self) -> dict:
        chans = []
        for i, (label, m) in enumerate(zip(self._labels, self._meters)):
            d = m.read_window()
            d.update(index=self._indexes[i], label=label)
            chans.append(d)
        rec = self._rec
        elapsed = rec.frames / SAMPLERATE if rec else 0.0
        path = rec.dir if rec else (self.store.workdir if self.store else Path.home())
        try:
            free = self.free_bytes(path)
        except OSError:
            free = 0
        n_files = len(self._indexes) * (2 if rec and rec.safety_writers else 1)
        rate = BYTES_PER_SEC_PER_FILE * max(n_files, 1)
        return {
            "state": self.state,
            "device": self._device_name,
            "channels": chans,
            "elapsed_s": round(elapsed, 1),
            "disk_free_gb": round(free / 1024**3, 1),
            "disk_minutes_left": int(free / rate / 60) if self._indexes else None,
            "events": list(self._events)[-8:],
            "dropped_frames": self._dropped,
            "take": rec.take_id if rec else None,
        }
