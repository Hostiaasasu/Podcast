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

titre "1/5  Outil d'installation (uv)"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh || erreur "Impossible de télécharger uv. Vérifie ta connexion internet."
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

titre "2/5  Python et dépendances (quelques minutes la première fois)"
uv sync --no-dev || erreur "L'installation des dépendances a échoué. Relance ce script ; si ça persiste, envoie la capture d'écran."

titre "3/5  Modèle de transcription (≈ 1,5 Go, une seule fois)"
uv run --no-dev podstudio download-model || echo "⚠️  Le modèle sera téléchargé plus tard, au premier lancement d'une analyse."

titre "4/5  Habillage animé (Remotion) : Node.js + composants (facultatif, ≈ 300 Mo)"
NODE_BIN=""
if [ -x ".tools/node/bin/node" ]; then
  NODE_BIN="$PWD/.tools/node/bin"
elif command -v node >/dev/null 2>&1 && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 18 ]; then
  NODE_BIN="$(dirname "$(command -v node)")"
else
  NA="x64"; [ "$ARCH" = arm64 ] && NA="arm64"
  BASE="https://nodejs.org/dist/latest-v20.x"
  FILE="$(curl -fsSL "$BASE/SHASUMS256.txt" 2>/dev/null | awk -v a="darwin-$NA.tar.gz" '$2 ~ a {print $2}' | head -1)"
  if [ -n "$FILE" ] && mkdir -p .tools && curl -fsSL "$BASE/$FILE" | tar -xz -C .tools; then
    rm -rf .tools/node && mv ".tools/${FILE%.tar.gz}" .tools/node && NODE_BIN="$PWD/.tools/node/bin"
  fi
fi
if [ -n "$NODE_BIN" ]; then
  export PATH="$NODE_BIN:$PATH"
  ( cd remotion && npm ci --no-audit --no-fund >/dev/null 2>&1 \
    && node -e "import('@remotion/renderer').then(m=>m.ensureBrowser()).then(()=>console.log('Navigateur de rendu prêt'))" ) \
    || echo "⚠️  Remotion non installé : le moteur « Design animé » sera indisponible (le moteur rapide marche)."
else
  echo "⚠️  Node.js introuvable : le moteur « Design animé » sera indisponible (le moteur rapide marche)."
fi

titre "5/5  Dossier de travail"
mkdir -p "$HOME/PodStudio"

titre "Installation terminée ✅"
echo "Double-clique sur « Lancer.command » pour démarrer PodStudio."
