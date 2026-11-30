#!/bin/bash
# En cas de problème : double-clique, puis envoie le fichier ~/PodStudio-diagnostic.txt.
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
uv run --no-dev podstudio diagnostic
echo; read -n 1 -s -r -p "Appuie sur une touche pour fermer."
