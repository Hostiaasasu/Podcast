"""Ligne de commande : `podstudio`, `podstudio diagnostic`, `podstudio repair`."""
from __future__ import annotations

import argparse
import platform
import socket
import sys
import threading
import webbrowser
from pathlib import Path


def _free_port(start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start


def cmd_run(args) -> int:
    import uvicorn
    from .server import create_app

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  PodStudio démarre sur {url}\n  (laisse cette fenêtre ouverte ; Ctrl+C pour quitter)\n")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app = create_app(fake_audio=args.fake_audio, workdir=args.workdir, fake_transcriber=args.fake_transcriber)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


def cmd_download_model(args) -> int:
    """Télécharge le modèle de transcription (une fois ; ~1,5 Go pour le modèle turbo)."""
    from .hardware import choose_profile, detect
    pr = choose_profile(detect())
    print(f"Téléchargement du modèle de transcription ({pr.whisper_backend}/{pr.whisper_model})…")
    try:
        if pr.whisper_backend == "mlx":
            from huggingface_hub import snapshot_download
            from .transcribe.backends import MLX_REPOS
            snapshot_download(MLX_REPOS.get(pr.whisper_model, pr.whisper_model))
        else:
            from faster_whisper import WhisperModel
            WhisperModel(pr.whisper_model, device="cpu", compute_type="int8")
    except Exception as e:  # noqa: BLE001
        print(f"Échec : {e}\nVérifie ta connexion ; PodStudio réessaiera au premier lancement d'une analyse.")
        return 1
    print("Modèle prêt ✅")
    return 0


def cmd_repair(args) -> int:
    from .audio.wav import repair_wav
    for f in args.files:
        try:
            n = repair_wav(Path(f))
            print(f"OK  {f} : {n} échantillons ({n / 48000:.1f} s)")
        except (OSError, ValueError) as e:
            print(f"ERREUR  {f} : {e}")
    return 0


def cmd_diagnostic(args) -> int:
    """Rapport à m'envoyer en cas de souci (aucune donnée personnelle)."""
    import shutil
    import time

    lines = ["=== PodStudio – diagnostic ==="]
    lines.append(f"Système : {platform.platform()}")
    mac = platform.mac_ver()[0]
    lines.append(f"macOS : {mac or 'n/a'}   Puce : {platform.machine()} "
                 f"({'Apple Silicon' if platform.machine() == 'arm64' else 'Intel' if platform.machine() in ('x86_64', 'AMD64') else '?'})")
    lines.append(f"Python : {sys.version.split()[0]}")
    from .hardware import choose_profile, detect
    hw = detect(); pr = choose_profile(hw)
    lines.append(f"Machine : {hw.chip}, {hw.ram_gb} Go RAM, {hw.cores} coeurs")
    lines.append(f"Profil perf : {pr.name} (transcription {pr.whisper_backend}/{pr.whisper_model}, "
                 f"vidéo matérielle H.264={pr.video_hw_h264} HEVC={pr.video_hw_hevc})")
    free = shutil.disk_usage(Path.home()).free / 1024**3
    lines.append(f"Espace disque libre : {free:.0f} Go")
    try:
        from .media import ffmpeg_exe, has_encoder
        lines.append(f"ffmpeg : {ffmpeg_exe()} (VideoToolbox H.264 : {'oui' if has_encoder('h264_videotoolbox') else 'non'}, "
                     f"HEVC : {'oui' if has_encoder('hevc_videotoolbox') else 'non'})")
        from .audio.process import check_filters
        check_filters()
        lines.append("Filtres audio (phase 3) : tous présents")
    except Exception as e:  # noqa: BLE001
        lines.append(f"ffmpeg / filtres audio : PROBLÈME — {e}")
    try:
        from . import remotion as _rm
        st = _rm.status()
        lines.append(f"Remotion (design animé) : {'prêt' if st['ready'] else 'non installé'} — Node : {st['node'] or 'introuvable'}")
    except Exception as e:  # noqa: BLE001
        lines.append(f"Remotion : PROBLÈME — {e}")
    try:
        from .recorder.backends import SoundDeviceBackend
        be = SoundDeviceBackend()
        ins = be.list_inputs()
        lines.append(f"Cartes son d'entrée ({len(ins)}) :")
        for d in ins:
            lines.append(f"  - [{d['id']}] {d['name']} — {d['max_input_channels']} entrée(s), "
                         f"{d['default_samplerate']:.0f} Hz")
        target = next((d for d in ins if "m-track" in d["name"].lower()), ins[0] if ins else None)
        if target:
            import numpy as np
            lines.append(f"Test de capture 2 s sur « {target['name']} » :")
            got = []
            st = be.open_input(target["id"], target["max_input_channels"], 48000, 1024,
                               lambda i, f, t, s: got.append(np.array(i)))
            st.start(); time.sleep(2.0); st.stop(); st.close()
            if got:
                a = np.concatenate(got)
                for c in range(a.shape[1]):
                    pk = float(np.abs(a[:, c]).max())
                    lines.append(f"  entrée {c + 1} : crête {20 * np.log10(pk) if pk > 0 else -120:.0f} dB"
                                 f"{'  <-- SILENCE ABSOLU : autorisation micro ?' if pk == 0 else ''}")
            else:
                lines.append("  aucune donnée reçue")
    except Exception as e:  # noqa: BLE001
        lines.append(f"Audio : ERREUR — {e}")
    out = "\n".join(lines)
    print(out)
    try:
        dest = Path.home() / "PodStudio-diagnostic.txt"
        dest.write_text(out, encoding="utf-8")
        print(f"\nRapport enregistré : {dest}")
    except OSError:
        pass
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="podstudio")
    sub = p.add_subparsers(dest="cmd")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--fake-audio", action="store_true", help="carte son simulée (démo/tests)")
    p.add_argument("--fake-transcriber", action="store_true", help="transcription simulée (démo/tests)")
    p.add_argument("--workdir", default=None)
    sub.add_parser("diagnostic")
    sub.add_parser("download-model")
    r = sub.add_parser("repair")
    r.add_argument("files", nargs="+")
    args = p.parse_args(argv)
    if args.cmd == "diagnostic":
        return cmd_diagnostic(args)
    if args.cmd == "download-model":
        return cmd_download_model(args)
    if args.cmd == "repair":
        return cmd_repair(args)
    return cmd_run(args)


if __name__ == "__main__":
    raise SystemExit(main())
