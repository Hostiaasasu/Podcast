#!/bin/bash
# Double-clique pour récupérer la dernière version de PodStudio.
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ -d .git ]; then
  git pull --ff-only && uv sync --no-dev && echo "Mise à jour terminée ✅"
else
  # installé par le lien en une ligne : on relance simplement l'installateur (il met à jour sans toucher aux épisodes)
  curl -fsSL https://raw.githubusercontent.com/Hostiaasasu/Podcast/main/get-podstudio.sh | PODSTUDIO_SKIP_LAUNCH=1 bash
fi
echo; read -n 1 -s -r -p "Appuie sur une touche pour fermer."
