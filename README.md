# Vigie — surveillance Frigate + IA locale + mémoire Hindsight

Système de vidéosurveillance domestique complet, 100 % local pour l'IA :
6 vues Reolink temps réel (dont double objectif TrackMix), détection + LPR +
face recognition, transcription audio FR (whisper GPU), descriptions
exhaustives par vision locale (Bonsai 2.5), alertes Telegram **par situation**
avec continuité narrative, et mémoire longue durée **Hindsight** (profils de
ré-identification, historique « déjà vu », transcriptions).

## Architecture

```
Caméras RTSP (AAC 16 kHz)
   │  input_args TCP + wallclock + genpts (fix flux RTP)
   ▼
Frigate 0.18 (docker, host network) ── détect + record par événement
   │            │                │
   │   semantic_search     audio_transcription      LPR + face_recognition
   │   (embeddings Jina)   (whisper small GPU,      (plaques, visages)
   │                       singleton + file d'attente)
   ▼                        ▼
MQTT (mosquitto 1883)   frigate/{cam}/audio/transcription
   │                        │
   ▼                        ▼
frigate-alerts.py          frigate-transcriptions.py (systemd --user)
  ─ vision Bonsai 2.5       → fiche Hindsight même hors événement
    (ACTION ≤25 mots pour Telegram
     + DETAILS exhaustif pour Hindsight)
  ─ situations : 1 sujet = 1 message (dedup face 5 min / plaque 15 min)
  ─ continuité : mémoire Hindsight injectée → jamais de redite,
    l'IA décrit l'ÉVOLUTION (« La même personne... »)
  ─ 📚 Déjà vu : occurrences passées du sujet (date/heure/caméra)
  ─ 👤 Profils : ré-identification par similarité d'embeddings
     (seuil 0.09 calibré) + surnom plausible + âge estimé
  ─ niveaux sonore/silencieux, preuves nocturnes, digest, anti-insectes
```

## Fichiers

| Fichier | Rôle |
|---|---|
| `config/config.yml` | config Frigate (caméras, audio, sémantique, MQTT) — secrets via `${FRIGATE_*}` |
| `docker-compose.yml` | Frigate + patch singleton whisper monté read-only |
| `patches/audio_transcription.py` | 1 modèle whisper partagé + verrou (file d'attente) |
| `frigate-alerts.py` | pipeline d'alertes v8 (ACTION/DETAILS, situations, profils, déjà-vu) |
| `frigate_profils.py` | profils statistiques de ré-identification (embeddings + attributs) |
| `frigate-transcriptions.py` | MQTT → Hindsight (toutes les transcriptions, même hors événement) |
| `frigate_intel.py` | recall Hindsight, Bonsai texte, véhicules connus |
| `frigate-trajets.py` | requêtes historiques (`--jour`, `--ask`, `--img`) |
| `frigate-briefs.py` | résumés matinaux/hebdo (+ présences 24 h) |
| `frigate_alerts_helpers.py`, `ptz_zoom.py` | helpers caméras / zoom PTZ CLI |
| `alerts.yml` | réglages : objets, niveaux, heures, poulailler |
| `known_objects.yml` | véhicules connus (auto-apprentissage) |
| `lieux.yml` | plan des lieux (repères pour les descriptions IA) |
| `systemd/` | unités (alertes root + user timers) |

## Installation

1. Copier le dossier sur l'hôte, remplir `.env` (cf. `.env.example`) et
   `~/.hermes/.env` (clés IA/Telegram/Hindsight) — chmod 600.
2. `docker compose up -d` (l'image Frigate 0.18 fait le reste).
3. `sudo cp systemd/frigate-alerts.service /etc/systemd/system/ && sudo systemctl enable --now frigate-alerts`
4. `cp systemd/frigate-* ~/.config/systemd/user/ && systemctl --user enable --now frigate-transcriptions.timer frigate-brief-matin.timer frigate-brief-hebdo.timer`
5. Mosquitto : `sudo apt install mosquitto && sudo systemctl enable --now mosquitto`

## Points d'attention (pièges éprouvés)

- **Flux RTP** : `input_args` TCP + `-use_wallclock_as_timestamps 1` +
  `-ffflags +genpts+discardcorrupt` obligatoires, sinon ~300 erreurs DTS/min.
- **Whisper « small » = zipformer anglais codé en dur** dans Frigate : passer
  `model_size: large` + `device: GPU` pour du whisper multilingue FR.
- **L'UI Frigate réécrit config.yml** et peut retirer les rôles `[record]` des
  sous-flux → erreur de validation au restart ; vérifier après usage UI.
- **Après mise à jour de l'image Frigate** : revérifier que le patch singleton
  est bien monté (`docker exec frigate grep -c get_shared_whisper ...`).
- Zoom PTZ sans audio sur le même flux (même micro sinon double transcription).
- Ne JAMAIS décrire les caméras comme sur batterie : toutes sur secteur.

## Hindsight

API :8888 (locale), UI :9990 via Netbird (port 9999 déjà pris par
merion-deploy-server). Toutes les fiches : événements détaillés, transcriptions,
présences, digests, profils — bank `Hermes`.
