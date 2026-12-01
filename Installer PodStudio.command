#!/bin/bash
# Double-clique (la 1re fois : clic droit → Ouvrir) pour installer PodStudio, puis il se lance tout seul.
cd "$(dirname "$0")"
xattr -dr com.apple.quarantine . 2>/dev/null || true
APP="$HOME/PodStudio-app"
if [ "$PWD" != "$APP" ]; then
  mkdir -p "$APP"
  { find "$APP" -mindepth 1 -maxdepth 1 ! -name .venv ! -name .tools -exec rm -rf {} + ; cp -R ./. "$APP/"; } || { echo "Copie impossible."; read -n 1 -s -r -p "Appuie sur une touche pour fermer."; exit 1; }
fi
cd "$APP"
chmod +x ./*.command install.sh 2>/dev/null
./install.sh --fast || { echo; read -n 1 -s -r -p "L'installation a échoué. Envoie une capture de cette fenêtre. Appuie sur une touche pour fermer."; exit 1; }
exec ./Lancer.command
