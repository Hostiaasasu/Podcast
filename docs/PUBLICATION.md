# Publier : le plus simple, sans friction, en meilleure qualité

*(Recherche faite le 30/11/2026 sur les documentations officielles. À revérifier avant toute automatisation : ces règles changent.)*

## Recommandation : un seul hébergeur gratuit, Spotify for Creators

| | Pourquoi |
|---|---|
| **Gratuit, vidéo native** | Une seule mise en ligne = vidéo + audio sur Spotify. |
| **Les autres plateformes sans rien faire** | Pour Apple Podcasts, Amazon Music, Deezer, etc., l'épisode part en **audio via le flux RSS** : tu soumets le flux **une seule fois** par plateforme, ensuite chaque nouvel épisode apparaît tout seul. |
| **Qualité** | Spotify recommande : MP4, H.264 ou H.265, **1080p ou plus, 25 Mbit/s CBR** (35 en 4K), 24/25/30/50/60 i/s, 1 image-clé par seconde, Rec.709, audio AAC / PCM / FLAC stéréo ≥ 128 kb/s, < 10 Go, < 4 h. PodStudio a un export « Qualité maximale (25 Mbit/s) » calé là-dessus. |
| **Contrainte** | **Pas d'API d'upload** : la mise en ligne se fait à la main sur creators.spotify.com (≈ 2 min). |

## Par épisode (≈ 5 min, sans outil technique)
1. PodStudio prépare le dossier de publication (vidéo, audio, titres, description, chapitres, transcription, cover).
2. **Spotify for Creators** : Nouvel épisode → choisir le fichier vidéo → coller titre/description → Publier.
3. **YouTube** : même vidéo + chapitres (YouTube Studio, 30 s).
4. **Clips 9:16** : TikTok / Reels / Shorts depuis les applis (les API de publication demandent des audits d'application, pas adaptées à une petite équipe).

## Et l'automatisation ?
- **YouTube (API officielle `videos.insert`)** : gratuit, 100 envois/jour. ⚠️ Les sources se contredisent : la documentation officielle dit que les envois d'un projet non vérifié **ne sont pas forcés en privé**, d'autres sources disent l'inverse. Seul un **test réel** sur votre compte tranchera. La connexion OAuth ajoute de la friction (compte test, jetons à renouveler). À faire en option, après un test.
- **Hébergeur payant avec API** (ex. Transistor, qui documente l'envoi de fichier par API, ≈ 19 $/mois) : l'audio serait publié sans clic, mais la **vidéo Spotify resterait manuelle** et ça coûte. Pas recommandé au départ.
- **Spotify for Creators** : aucune API publique d'envoi (les outils qui prétendent « publier sur Spotify » passent par un flux RSS).

## Décision pour la phase 7
PodStudio **prépare tout** (fichiers aux bonnes spécifications + textes à copier) et **ouvre les pages d'envoi** ; aucune publication directe en V1. L'API YouTube pourra s'ajouter si le test est concluant.
