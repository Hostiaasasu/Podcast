# PodStudio

Outil local pour Mac (Intel ou Apple Silicon) : enregistrer un podcast en qualité maximale, puis monter, sous-titrer et publier. Tout tourne sur ton Mac.

> **État : phases 1 (enregistrement), 2 (import, synchro, transcription), 3 (audio pro) 4 (rush simple + habillage de marque) et 5 (montage multicaméra) 6 (clips courts) et 7 (pack de publication).**

## Installer (pour toi et l'équipe)

**Le plus simple : une ligne dans le Terminal** (Spotlight ⌘+Espace → « Terminal » → coller → Entrée) :
```
curl -fsSL https://raw.githubusercontent.com/Hostiaasasu/Podcast/main/get-podstudio.sh | bash
```
Ça télécharge, installe et lance PodStudio, puis crée un raccourci **PodStudio** sur le Bureau (double-clic ensuite). Le modèle de transcription et l'habillage animé s'installent **en arrière-plan** : tu peux déjà ouvrir l'appli. La même ligne **met à jour** PodStudio plus tard (les épisodes ne sont jamais touchés).
⚠️ Cette ligne ne marche que si le dépôt GitHub est **public**.

**Dépôt privé : le fichier `PodStudio.zip`.** Sur ton Mac, dans le dossier du projet : `./scripts/make-zip.sh` crée `PodStudio.zip` sur le Bureau. Envoie-le par Drive ou AirDrop ; l'équipe le dézippe et double-clique sur **Installer PodStudio.command** (la première fois : clic droit → Ouvrir). Pour mettre à jour : tu refais un zip.

*Alternative pour toi (développeur) :* `git clone https://github.com/Hostiaasasu/Podcast.git ~/podcast && cd ~/podcast && ./install.sh` (le Mac propose parfois d'installer les « outils de développement » : accepte, puis relance).

Durée honnête : **moins d'une minute de ton temps** (une ligne à coller), mais 5 à 10 minutes de machine la première fois (téléchargements ≈ 1 à 2 Go selon la connexion), pendant lesquelles tu peux faire autre chose.
2. Compatible **macOS 11 (Big Sur) ou plus récent**, Mac **Apple Silicon** (rapide) ou **Intel** (lent pour la transcription). L'installation télécharge le modèle de transcription (≈ 1,5 Go) : prévois une bonne connexion.
3. ffmpeg est embarqué : pas besoin de Homebrew.

## Utiliser
**Le plus simple : page « Faire l'épisode ».** Importe les fichiers de l'épisode (menu Outils → Importer & transcrire), puis un seul bouton enchaîne la synchro, la transcription, le son pro, le montage vidéo, les moments forts et les textes. À la fin, 2 minutes de relecture (clips, titres, description) puis « Publier ». Les pages détaillées (Rush, Multicam, Audio pro…) restent dans le menu **Outils** pour corriger un point précis ; leurs réglages fins sont repliés sous « Réglages avancés ».

**Charte Hosticast V2 :** l'interface et tout ce qui sort (sous-titres, clips, pochette, vignette) utilisent Nuit `#17102E`, Corail `#FF4F6E`, Archivo et Instrument Serif (polices libres, incluses). Pour ajouter le **logo** (PNG blanc transparent) et une **photo de fond** des pochettes : Outils → Rush → carte « Marque » → Choisir… puis Enregistrer. Le logo apparaît alors aussi en haut de chaque page.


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

## Clips courts (page « Clips »)

1. **Clé Claude** : colle ta clé API Anthropic (créée sur console.anthropic.com) dans « Claude » : elle reste sur ton Mac (fichier privé), ou fournis-la par `ANTHROPIC_API_KEY`. **Seul le texte de la transcription** est envoyé à Anthropic (ni audio, ni vidéo). Modèle par défaut : Claude Opus 5.5 ; Sonnet 5.5 (moins cher) et Haiku 5.5 sont au choix. Ordre de grandeur : un épisode de 2 h ≈ 35 000 tokens envoyés (à peu près quelques dizaines de centimes avec Opus 5.5 ; à vérifier sur ta console). Sans clé : mode « sans IA » (règles locales, moins fin).
2. **Trouver les moments forts** : 10 à 20 clips de 20 à 60 s, chacun avec un titre, une catégorie (accroche, punchline, conseil, histoire, chiffre, controverse), un **score** et la **raison** du choix. Quoi que réponde le modèle, PodStudio garantit : durée dans la fourchette, début et fin sur des **phrases complètes**, pas de chevauchement.
3. **Valider** : ✓ approuver, ✗ rejeter, renommer, déplacer le début/la fin **phrase par phrase**, écouter dans l'aperçu ; approuver/rejeter en lot selon le score.
4. **Exporter** les clips approuvés en **9:16** : cadrage sur celui qui parle (caméra serrée, ou visage dans le plan large), léger mouvement et zooms d'emphase, **sous-titres animés** dans la zone sûre des réseaux (mot actif en surbrillance, mots clés encadrés), carte de titre (moteur animé), son à **−14 LUFS**.

Limites : la qualité du choix dépend du modèle et de la transcription (relis toujours) ; avec le moteur « sans IA », les scores sont indicatifs ; les clips verticaux d'un épisode à plusieurs caméras ne montrent jamais le plan large.

## Archiver sur Google Drive et libérer la place (menu Outils → Archiver)
Quand un épisode est terminé : choisis ton Drive (détecté automatiquement s'il est installé) et clique **Archiver**. PodStudio copie tout, **relit chaque copie et la compare à l'original (empreinte SHA-256)**, et seulement ensuite supprime l'épisode du Mac (enregistrements, sons, vidéos exportées). Au moindre doute (copie différente, Drive déconnecté, annulation), **rien n'est supprimé**. Les fichiers importés d'origine (vidéos des caméras, micros) ne sont supprimés que si tu coches la case. « Restaurer » ramène tout. Les fichiers de calcul recalculables (aperçus) ne sont pas envoyés.
⚠️ Pour que ça libère vraiment de la place, Google Drive doit être en mode **« Diffuser les fichiers »** (et non « Mettre en miroir »), et il faut le laisser finir de synchroniser avant d'éteindre le Mac.

## Publier (page « Publier »)
PodStudio **prépare tout** pour publier en ≈ 5 minutes ; il ne publie pas à ta place (Spotify n'a pas d'API d'envoi : voir [`docs/PUBLICATION.md`](docs/PUBLICATION.md)).
1. **Épisode** : nom du podcast, n° d'épisode, auteur, liens à ajouter (PodStudio n'invente jamais de lien).
2. **Textes** : Claude (ou le mode « sans IA ») propose 3 titres, une description, des chapitres, des points clés, des hashtags et une citation. Tout est modifiable ; la citation est toujours recopiée mot pour mot de l'épisode. Ta clé API se règle sur la page Clips.
3. **Dossier** (`exports/publication/<épisode>/`) : `episode.mp3` (192 kb/s, étiquettes ID3, pochette et chapitres intégrés), `episode-master.wav` (24 bits, option), `episode.mp4`, `cover-3000.jpg`, vignette YouTube 1280×720, `transcript.srt/.txt`, `youtube.txt` et `spotify.txt` (à copier-coller), `chapters.txt`, `citation.txt`, les clips verticaux exportés et leurs légendes, et un `LISEZ-MOI.txt`. Des boutons ouvrent Spotify for Creators et YouTube Studio.

Si tu publies la vidéo « rush » (avec coupes), les chapitres et les sous-titres suivent automatiquement les coupes. Les avertissements (moins de 3 chapitres, vidéo sous 1080p, description trop longue…) s'affichent avant que tu envoies quoi que ce soit.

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
| « Clé API refusée » / « Trop de requêtes » / « plus de crédit » | La clé est fausse, la limite de ton compte est atteinte, ou il n'y a plus de crédit : vérifie sur console.anthropic.com. Le mode « sans IA » marche sans clé. |
| La transcription est lente / la mémoire sature | Ferme Chrome/Slack/Zoom pendant l'analyse (surtout avec 8 Go de RAM). |

Autre souci ? Double-clique `diagnostic.command` et envoie le fichier `~/PodStudio-diagnostic.txt`.

## Développement

```
uv sync            # installe tout, y compris les tests
uv run podstudio --fake-audio   # démo sans carte son
uv run pytest
```
