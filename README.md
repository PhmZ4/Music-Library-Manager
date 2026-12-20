# Music-Library-Manager

Application web monousers de gestion d'une bibliothèque musicale (WAV, FLAC, DSF, ISO SACD) hébergée sur un serveur Linux : indexation, métadonnées, extraction d'ISO SACD, enrichissement via MusicBrainz. La lecture est assurée par Lyrion Music Server (hors périmètre).

## Documents

| Doc | Contenu |
|---|---|
| [docs/cadrage.md](docs/cadrage.md) | Note de cadrage v6 — périmètre et décisions (D1–D10), **référence unique de périmètre** |
| [docs/architecture/00-synthese.md](docs/architecture/00-synthese.md) | Vue d'ensemble, composants, flux — **point d'entrée du dossier d'architecture** |
| [docs/architecture/01-modele-de-donnees.md](docs/architecture/01-modele-de-donnees.md) | Schéma SQLite complet, FTS, sauvegarde |
| [docs/architecture/02-api.md](docs/architecture/02-api.md) | Endpoints, file de jobs, écrans frontend (HTMX) |
| [docs/architecture/03-infrastructure-docker.md](docs/architecture/03-infrastructure-docker.md) | Conteneur, image, volumes, exploitation |
| [docs/architecture/04-protocole-audit-wav.md](docs/architecture/04-protocole-audit-wav.md) | Protocole de confirmation de D8 (phase 0) |
| [docs/taches-nocturnes.md](docs/taches-nocturnes.md) | Tâche nocturne d'indexation : scan → hash → DR automatiques |

## Arborescence

    docs/          cadrage + dossier d'architecture (+ decisions/ pour les ADR)
    docker/        Dockerfile, docker-compose.yml
    requirements.txt
    src/mlm/       code applicatif (à partir de la phase 1)

## Cycle de développement

Travail sur des branches `hermes/…` → PR → relecture → merge sur `main` (push direct sur `main` interdit par hook).

## Phases

0 cadrage final + image Docker + schéma + audit WAV → 1 indexation/catalogue → 2 recherche → 3 édition des tags → 4 module ISO → 5 module MusicBrainz → 6 doublons/sauvegarde/doc. Détail : cadrage §11.