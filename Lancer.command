#!/bin/bash
# Double-clique sur ce fichier pour lancer PodStudio.
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ ! -d .venv ] || ! command -v uv >/dev/null 2>&1; then
  echo "Première utilisation : installation en cours…"
  ./install.sh || { echo; read -n 1 -s -r -p "Appuie sur une touche pour fermer."; exit 1; }
fi
uv run --no-dev podstudio || { echo; echo "PodStudio s'est arrêté avec une erreur. Lance « diagnostic.command » et envoie le résultat."; read -n 1 -s -r -p "Appuie sur une touche pour fermer."; }
