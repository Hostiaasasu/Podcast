#!/bin/bash
# Fabrique PodStudio.zip (code seulement, sans épisodes ni clés) à partager par Drive / AirDrop avec l'équipe.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-$HOME/Desktop/PodStudio.zip}"
git archive --format=zip --prefix=PodStudio/ -o "$OUT" HEAD
echo "Créé : $OUT ($(du -h "$OUT" | cut -f1))"
echo "Partage ce fichier : l'équipe le dézippe puis double-clique sur « Installer PodStudio.command » (1re fois : clic droit → Ouvrir)."
