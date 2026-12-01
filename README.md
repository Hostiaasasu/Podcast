# PodStudio

Outil local pour Mac (Intel ou Apple Silicon) : enregistrer un podcast en qualité maximale, puis monter, sous-titrer et publier. Tout tourne sur ton Mac.

> **État : phases 1 (enregistrement), 2 (import, synchro, transcription), 3 (audio pro) 4 (rush simple + habillage de marque) et 5 (montage multicaméra).** Les suivantes (clips, pack de publication) arrivent ensuite.

## Installer (une seule fois)

1. Sur ton Mac, ouvre le **Terminal** et colle :
   ```
   git clone https://github.com/Hostiaasasu/podcast.git ~/podcast && cd ~/podcast && ./install.sh
   ```
   (si le Mac propose d'installer les « outils de développement », accepte, puis relance la commande).
2. Compatible **macOS 11 (Big Sur) ou plus récent**, Mac **Apple Silicon** (rapide) ou **Intel** (lent pour la transcription). L'installation télécharge le modèle de transcription (≈ 1,5 Go) : prévois une bonne connexion.
3. ffmpeg est embarqué : pas besoin de Homebrew.

## Utiliser

1. Branche la carte son, **allume le bouton 48V** (micros à condensateur type Rode NT1).
2. Double-clique sur **`Lancer.command`**. Le navigateur s'ouvre.
   - Au premier lancement, macOS demande l'accès au **micro** : clique sur **OK**.
3. Crée l'épisode → choisis la carte son et les entrées → fais le **test micro** (30 s) → **Enregistrer**.

Les fichiers sont dans `~/PodStudio/<date>_<épisode>/recordings/take-001/` : un WAV 24 bits / 48 kHz par micro, tous parfaitement synchronisés.

## Importer, synchroniser, transcrire (page « Importer & transcrire »)

1. **Fichiers :** « Utiliser les micros de la dernière prise » + « Ajouter un dossier… » (vidéos des caméras). Les vidéos **ne sont pas copiées**.
2. **Analyser :** crée des proxies légers, synchronise chaque caméra sur les micros (décalage **et** dérive), transcrit au mot, attribue chaque mot au micro qui parle. Annulable ; si ça s'arrête, relancer **reprend où ça s'était arrêté**.
3. **Glossaire :** une ligne par terme (`Hostiaa`, `Airbnb = air b n b`). Corrige tout le texte, y compris les sous-titres.
4. **Éditeur :** clique sur l'heure pour voir la vidéo à cet endroit, corrige une ligne, change le locuteur, « remplacer partout », export `.srt` / `.txt`.

## Audio pro (page « Audio pro »)

1. Choisis un **préréglage** (« Naturel », « Podcast pro », « Pièce difficile ») puis ajuste les curseurs si besoin. Tu peux enregistrer tes propres préréglages.
2. **Écouter avant / après** : génère un extrait de 30 s, puis bascule entre « A · Brut » et « B · Traité » **au même volume**.
3. **Traiter l'épisode** : filtre passe-haut, réduction de bruit, **anti-diaphonie** (un micro baisse quand l'autre domine), de-esser, EQ, compresseur léger, **équilibrage des voix**, mixage stéréo à **−16 LUFS** avec limiteur (pic réel ≤ −1 dB). Sortie : `audio/final.wav` (24 bits).
4. **Musique** : intro, outro et fond (importés avec le type « Musique ») ; la musique **baisse toute seule quand on parle** et remonte dans les pauses.

Conseil NT1 : ce sont des micros très sensibles à la pièce. Si la diaphonie reste forte à l'écoute, choisis « Pièce difficile », éloigne les micros l'un de l'autre et rapproche chacun de sa bouche.

## Rush simple (page « Rush »)

Dépose **une vidéo** (1 caméra, son de la caméra), clique **Analyser** (page « Importer & transcrire »), puis sur « Rush » :
1. **Coupes automatiques** : silences raccourcis, hésitations (« euh »…) supprimées, coupes calées sur les images et sur les creux de voix. Tu vois ce qui est retiré et tu peux **remettre** un passage.
2. **Son** : nettoyé et normalisé à −16 LUFS ; **image** : recadrage doux sur le visage et zoom léger à chaque coupe (masque les « jump cuts »).
3. **Sous-titres** aux couleurs de ta **marque** (couleurs, police, logo, style : mot actif en couleur, encadré, karaoké ou simple), placés dans la zone sûre des réseaux.
4. **Export 16:9 et 9:16**, qualité réglable (jusqu'à 25 Mbit/s, la recommandation de Spotify).

**Deux moteurs de sous-titres :** *Rapide (ffmpeg)* pour tout, y compris 1 h de vidéo ; *Design animé (Remotion)* pour des clips courts (carte de titre, sous-titres animés) : très beau, mais ≈ 1 min de calcul pour 20 s de vidéo. Remotion est **gratuit jusqu'à 3 personnes** dans l'équipe.

## Montage multicaméra (page « Multicam »)

Pour un podcast filmé avec un **plan large** et un **plan serré par personne** (+ un micro par personne).
1. Dans « Importer & transcrire », importe les micros et les caméras, puis **Analyser** : les caméras sont synchronisées sur les micros (décalage **et** dérive).
2. Page « Multicam » : indique ce que filme chaque caméra (PodStudio devine d'après les noms de fichiers : « large », le prénom du micro…).
3. **Générer le montage** : serré sur celui qui parle, plan large quand les deux parlent vraiment ensemble, petite respiration en plan large pendant un long monologue, durée minimale d'un plan (2 s), coupe juste *avant* la prise de parole, interjections (« mm ») ignorées, léger zoom sur les moments forts.
4. **Valider** : frise des plans (une couleur par caméra), lecteur qui suit le montage, et outils pour changer la caméra d'un plan, le couper, le fusionner, décaler ses bornes, ou corriger un sous-titre.
5. **Exporter** : MP4 (H.264 ou HEVC, jusqu'à 25 Mbit/s) + **EDL** (Premiere, DaVinci, Final Cut 7) + **FCPXML** (Final Cut, DaVinci) pour retoucher ailleurs. Les fichiers de caméras doivent rester à leur place.

Limites : coupes franches (pas de fondu), 16:9 seulement (les formats verticaux = clips, phase 6), les zooms et sous-titres brûlés ne sont que dans le MP4.

## Publier
Voir [`docs/PUBLICATION.md`](docs/PUBLICATION.md) : le plus simple est **Spotify for Creators** (gratuit, vidéo native, diffusion automatique vers Apple/Amazon/Deezer par RSS). Pas de publication directe en V1.

Une seule caméra sans micro séparé ? Importe juste la vidéo : son son est transcrit (mode « rush »).

**Mettre à jour :** double-clique sur `Mettre a jour.command`.

## Dépannage (5 cas les plus probables)

| Problème | Solution |
|---|---|
| **Silence absolu** sur les vumètres | Réglages Système → Confidentialité et sécurité → **Micro** → active **Terminal**. Relance `Lancer.command`. Vérifie aussi le câble et le **48V**. |
| La carte son n'apparaît pas | Débranche/rebranche en USB, clique **Actualiser**. Ferme les autres applis audio (Zoom, Logic, GarageBand). |
| « La carte son n'accepte pas 48 kHz » | Applications → Utilitaires → **Configuration audio et MIDI** → choisis la carte → format **48 000 Hz**. |
| `Lancer.command` refuse de s'ouvrir (« développeur non identifié ») | Clic droit sur le fichier → **Ouvrir** → **Ouvrir**. |
| Saturation (SATURATION rouge) / son faible | Baisse ou monte le **gain** de la carte son : crêtes visées vers **−12 dB**. |

| « Synchro : échec » | Le son de la caméra est trop différent des micros. Fais le **bip de synchro** (activé par défaut) ou un clap net devant la caméra. |
| « Design animé » indisponible | Node.js n'a pas pu s'installer : relance `install.sh`. Le moteur « Rapide (ffmpeg) » marche sans. |
| « Caméra non synchronisée » | Le son de la caméra ressemble trop peu aux micros. Garde le **bip de synchro** (début + fin) et fais un **clap** devant les caméras, puis relance l'analyse. |
| La transcription est lente / la mémoire sature | Ferme Chrome/Slack/Zoom pendant l'analyse (surtout avec 8 Go de RAM). |

Autre souci ? Double-clique `diagnostic.command` et envoie le fichier `~/PodStudio-diagnostic.txt`.

## Développement

```
uv sync            # installe tout, y compris les tests
uv run podstudio --fake-audio   # démo sans carte son
uv run pytest
```
