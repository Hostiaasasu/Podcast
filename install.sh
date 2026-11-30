#!/bin/bash
# PodStudio – installation (Mac Intel ou Apple Silicon, macOS 11 ou plus récent)
set -euo pipefail
cd "$(dirname "$0")"

titre() { printf '\n\033[1m%s\033[0m\n' "$*"; }
erreur() { printf '\n\033[31mERREUR : %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || erreur "PodStudio fonctionne uniquement sur Mac."
VERSION="$(sw_vers -productVersion)"
MAJEUR="${VERSION%%.*}"
if [ "$MAJEUR" -lt 11 ]; then
  erreur "macOS $VERSION est trop ancien. PodStudio demande macOS 11 (Big Sur) ou plus récent."
fi
ARCH="$(uname -m)"
titre "Mac détecté : macOS $VERSION, puce $([ "$ARCH" = arm64 ] && echo 'Apple Silicon' || echo 'Intel')"

titre "1/4  Outil d'installation (uv)"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh || erreur "Impossible de télécharger uv. Vérifie ta connexion internet."
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

titre "2/4  Python et dépendances (quelques minutes la première fois)"
uv sync --no-dev || erreur "L'installation des dépendances a échoué. Relance ce script ; si ça persiste, envoie la capture d'écran."

titre "3/4  Modèle de transcription (≈ 1,5 Go, une seule fois)"
uv run --no-dev podstudio download-model || echo "⚠️  Le modèle sera téléchargé plus tard, au premier lancement d'une analyse."

titre "4/4  Dossier de travail"
mkdir -p "$HOME/PodStudio"

titre "Installation terminée ✅"
echo "Double-clique sur « Lancer.command » pour démarrer PodStudio."
