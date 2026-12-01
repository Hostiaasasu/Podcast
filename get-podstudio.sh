#!/bin/bash
# PodStudio – installation (ou mise à jour) en UNE ligne, à coller dans l'app « Terminal » :
#   curl -fsSL https://raw.githubusercontent.com/Hostiaasasu/Podcast/main/get-podstudio.sh | bash
# Relancer la même ligne met PodStudio à jour (tes épisodes ne sont jamais touchés).
set -euo pipefail
REPO="${PODSTUDIO_REPO:-Hostiaasasu/Podcast}"
BRANCH="${PODSTUDIO_BRANCH:-main}"
APP="${PODSTUDIO_APP:-$HOME/PodStudio-app}"

titre() { printf '\n\033[1m%s\033[0m\n' "$*"; }
erreur() { printf '\n\033[31mERREUR : %s\033[0m\n' "$*" >&2; exit 1; }

if [ -z "${PODSTUDIO_TEST:-}" ]; then
  [ "$(uname)" = "Darwin" ] || erreur "PodStudio fonctionne uniquement sur Mac."
fi
titre "PodStudio : téléchargement"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if [ -n "${PODSTUDIO_SRC_TARBALL:-}" ]; then
  cp "$PODSTUDIO_SRC_TARBALL" "$TMP/src.tgz"
else
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/heads/$BRANCH" -o "$TMP/src.tgz" \
    || erreur "Téléchargement impossible. Si le dépôt est privé, ce lien ne marche pas : demande le fichier « PodStudio.zip » à Kays et double-clique sur « Installer PodStudio.command » dedans."
fi
mkdir -p "$TMP/x" && tar -xzf "$TMP/src.tgz" -C "$TMP/x" --strip-components=1 || erreur "Archive illisible."
[ -f "$TMP/x/install.sh" ] || erreur "Archive inattendue (install.sh manquant)."

titre "PodStudio : mise en place dans $APP"
mkdir -p "$APP"
# on remplace le code mais on garde l'environnement déjà installé (.venv, .tools)
find "$APP" -mindepth 1 -maxdepth 1 ! -name .venv ! -name .tools -exec rm -rf {} +
cp -R "$TMP/x/." "$APP/"
chmod +x "$APP"/*.command "$APP"/install.sh 2>/dev/null || true

if [ -n "${PODSTUDIO_SKIP_INSTALL:-}" ]; then
  titre "Terminé (installation sautée)"
  exit 0
fi
cd "$APP"
./install.sh --fast
[ -n "${PODSTUDIO_SKIP_LAUNCH:-}" ] && { titre "Mise à jour terminée ✅"; exit 0; }
titre "Lancement de PodStudio"
exec ./Lancer.command
