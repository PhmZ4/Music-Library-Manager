# 00 — Synthèse de l'architecture

Document d'entrée du dossier d'architecture. Il donne la vue d'ensemble, le dictionnaire des composants et l'index des autres documents. Il se base sur la note de cadrage v6 (`docs/cadrage.md`), seule référence de périmètre.

## 1. Vision

Music-Library-Manager est une application web **monousers**, livrée en **un seul conteneur Docker**, qui gère la bibliothèque musicale d'un serveur Linux : indexation, catalogue, édition des métadonnées, extraction des ISO SACD et enrichissement des métadonnées via MusicBrainz. Elle n'est ni un lecteur, ni un serveur audio : la lecture est assurée par Lyrion Music Server (LMS).

Principes directeurs :

1. **Le disque est la source de vérité des fichiers, la base SQLite est la source de vérité du catalogue** — la base est reconstruisible à tout moment par un rescan complet
2. **Aucune action destructive sans garde-fou** : vérification d'intégrité avant suppression d'ISO (D4), validation humaine systématique pour les écritures MusicBrainz (D2/D9), journal de toutes les écritures de tags (D7)
3. **Aucun fichier existant n'est renommé ni déplacé**, sauf la sortie de quarantaine (D5)
4. **Les opérations longues sont des jobs** : séquentiels, suivis, repris après interruption

## 2. Vue d'ensemble

```mermaid
flowchart TD
    U["Navigateur (tunnel SSH / réseau local)"] --> WEB["Frontend HTMX (servi par FastAPI)"]
    WEB --> API["API FastAPI (écoute 127.0.0.1:8080)"]
    API --> DB[("SQLite (fichier dans /data)")]
    API --> SCAN["Indexeur (scan initial + incrémental)"]
    API --> JOB["File de jobs (séquentielle)"]
    JOB --> SE["sacd_extract (processus enfant)"]
    JOB --> MBCLIENT["Client MusicBrainz (HTTPS)"]
    SCAN --> FS["Volume /music (Music/Genre/Artiste/Album, _a_classer, _depot_iso)"]
    API --> FS
    JOB --> FS
    MBCLIENT -->| "HTTPS sortant" | MB["musicbrainz.org + coverartarchive.org"]
    API -.->|"bannière de rappel"| LMS["Lyrion Music Server (rescan manuel, D10)"]
```

## 3. Dictionnaire des composants

| Composant | Rôle | Dépendances | Document |
|---|---|---|---|
| **API FastAPI** | Endpoints REST + rendu des pages HTMX | SQLite, indexeur, file de jobs, client MusicBrainz | 02 |
| **Frontend HTMX** | Pages servies par le backend, sans framework JS lourd | API (mêmes endpoints en mode JSON) | 02 |
| **Indexeur** | Scan initial et incrémental du volume `Music/`, mise à jour de la base | SQLite, `mutagen` | 01 |
| **File de jobs** | Exécution séquentielle des opérations longues (extraction ISO, lots d'enrichissement), avec statut, progression, reprise | `sacd_extract`, client MusicBrainz, API | 02 |
| **Client MusicBrainz** | Requêtes lookup/release/pochette, cache local des réponses | Réseau HTTPS | 02 |
| **Gestionnaire de tags** | Lecture/écriture FLAC, WAV, DSF via `mutagen`, application de la politique par format, alimentation du journal (D7) | `mutagen`, SQLite | 01 |
| **Base SQLite** | Catalogue, jobs, journaux, cache MusicBrainz, paramètres | — | 01 |
| **Image Docker** | Python + `mutagen` + `sacd_extract` + dépendances | — | 03 |
| **Script de sauvegarde** | `sqlite3 .backup` quotidien, rétention 7 jours | Base SQLite | 03 |

## 4. Flux de données principaux

1. **Indexation** : l'indexeur parcourt `Music/`, lit les tags de chaque piste (`mutagen`), détecte les images d'album et les ISO ; met à jour `tracks`, `albums`, `artists`, `images`, `iso_files`. Un fichier supprimé du disque est marqué comme manquant (rapport F7), jamais effacé de la base sans action explicite.
2. **Extraction ISO** : job lancé depuis la vue ISO → vérification espace disque → `sacd_extract` écrit dans `Music/_a_classer/...` → vérification d'intégrité → suppression de l'ISO (D4) ou conservation → pistes indexées avec statut « quarantaine ».
3. **Enrichissement** : l'utilisateur valide des champs proposés → le gestionnaire de tags écrit les fichiers (D7 : journal) → la base est mise à jour → sortie de quarantaine éventuelle (D5) → bannière de rescan LMS (D10).

## 5. Index des documents

| Doc | Contenu | Phase de référence |
|---|---|---|
| [01 — Modèle de données](01-modele-de-donnees.md) | Schéma SQLite complet (tables, colonnes, index, FTS), migrations, sauvegarde/restore, ERD | Phase 0 |
| [02 — API](02-api.md) | Endpoints REST, file de jobs, formats d'erreur, écrans frontend (HTMX) | Phases 1–5 |
| [03 — Infrastructure Docker](03-infrastructure-docker.md) | Dockerfile, compose, volumes, variables, accès 127.0.0.1, sauvegarde | Phase 0 |
| [04 — Protocole d'audit WAV](04-protocole-audit-wav.md) | Protocole d'investigation pour confirmer ou corriger D8 (politique de tags WAV) | Phase 0 |

## 6. Décisions du cadrage rappelées (D1–D10)

| # | Décision |
|---|---|
| D1 | MBID stockés dans les tags des fichiers et dans la base |
| D2 | Enrichissement : tous les champs manquants, avec validation humaine systématique |
| D3 | Pochettes JPEG ~1000 px, nommée d'après l'album, dans le dossier album |
| D4 | ISO supprimés après vérification d'intégrité ; validation humaine en cas de doute ; paramètre « conserver les ISO » |
| D5 | Quarantaine `Music/_a_classer/` jusqu'à validation, puis déplacement (seul déplacement autorisé) |
| D6 | Doublons : hash exact + formats mixtes ; rapport, actions validées une à une |
| D7 | Toutes les écritures de tags journalisées (entité, champ, ancienne → nouvelle, source, horodatage) |
| D8 | WAV : écriture en chunk ID3v2 ; BEXT seulement s'il existe déjà (confirmé par l'audit, doc 04) |
| D9 | Détection ISO sur tout `Music/` + dossier de dépôt `Music/_depot_iso/` |
| D10 | Rescan LMS manuel ; bannière de rappel ; API LMS = extension future hors périmètre |

## 7. Convention de nommage des fichiers

- Documents d'architecture : `NN-slug.md` (préfixe numérique = ordre de lecture)
- Code : paquet Python `src/mlm/` (Music-Library-Manager), sous-modules par composant (`api/`, `indexer/`, `jobs/`, `tags/`, `mb/`, `db/`)
- Les documents de ce dossier évoluent avec les phases ; les décisions de périmètre changent **uniquement** dans `docs/cadrage.md` (et éventuellement un ADR dans `docs/decisions/` si la décision contredit un document existant)
