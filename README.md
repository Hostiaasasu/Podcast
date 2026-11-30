# PodStudio

Outil local pour Mac (Intel ou Apple Silicon) : enregistrer un podcast en qualité maximale, puis monter, sous-titrer et publier. Tout tourne sur ton Mac.

> **État : phase 1 (enregistrement).** Les phases suivantes (import/transcription, audio pro, rushs, multicam, clips, publication) arrivent ensuite.

## Installer (une seule fois)

1. Sur ton Mac, ouvre le **Terminal** et colle :
   ```
   git clone https://github.com/Hostiaasasu/podcast.git ~/podcast && cd ~/podcast && ./install.sh
   ```
   (si le Mac propose d'installer les « outils de développement », accepte, puis relance la commande).
2. Compatible **macOS 11 (Big Sur) ou plus récent**, Mac **Intel** ou **Apple Silicon**.

## Utiliser

1. Branche la carte son, **allume le bouton 48V** (micros à condensateur type Rode NT1).
2. Double-clique sur **`Lancer.command`**. Le navigateur s'ouvre.
   - Au premier lancement, macOS demande l'accès au **micro** : clique sur **OK**.
3. Crée l'épisode → choisis la carte son et les entrées → fais le **test micro** (30 s) → **Enregistrer**.

Les fichiers sont dans `~/PodStudio/<date>_<épisode>/recordings/take-001/` : un WAV 24 bits / 48 kHz par micro, tous parfaitement synchronisés.

**Mettre à jour :** double-clique sur `Mettre a jour.command`.

## Dépannage (5 cas les plus probables)

| Problème | Solution |
|---|---|
| **Silence absolu** sur les vumètres | Réglages Système → Confidentialité et sécurité → **Micro** → active **Terminal**. Relance `Lancer.command`. Vérifie aussi le câble et le **48V**. |
| La carte son n'apparaît pas | Débranche/rebranche en USB, clique **Actualiser**. Ferme les autres applis audio (Zoom, Logic, GarageBand). |
| « La carte son n'accepte pas 48 kHz » | Applications → Utilitaires → **Configuration audio et MIDI** → choisis la carte → format **48 000 Hz**. |
| `Lancer.command` refuse de s'ouvrir (« développeur non identifié ») | Clic droit sur le fichier → **Ouvrir** → **Ouvrir**. |
| Saturation (SATURATION rouge) / son faible | Baisse ou monte le **gain** de la carte son : crêtes visées vers **−12 dB**. |

Autre souci ? Double-clique `diagnostic.command` et envoie le fichier `~/PodStudio-diagnostic.txt`.

## Développement

```
uv sync            # installe tout, y compris les tests
uv run podstudio --fake-audio   # démo sans carte son
uv run pytest
```
