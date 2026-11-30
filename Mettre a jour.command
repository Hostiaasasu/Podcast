#!/bin/bash
# Double-clique pour récupérer la dernière version de PodStudio.
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
git pull --ff-only && uv sync --no-dev && echo "Mise à jour terminée ✅"
echo; read -n 1 -s -r -p "Appuie sur une touche pour fermer."
