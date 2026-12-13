# 01 — Modèle de données (SQLite)

Base SQLite unique, fichier `/data/mlm.db` dans le conteneur (volume dédié, séparé du volume musique). Journal WAL activé, `foreign_keys=ON` à chaque connexion. La base est **entièrement reconstruisible** par un rescan complet du disque — elle est un cache riche, pas une archive.

## 1. Diagramme entités-relations

```mermaid
erDiagram
    artists ||--o{ albums : "contient"
    albums ||--o{ tracks : "contient"
    albums ||--o| images : "a une pochette"
    iso_jobs ||--o{ tracks : "produit"
    albums ||--o{ enrich_candidates : "propose"
    albums ||--o{ issues : "concerne"
    tracks ||--o{ issues : "concerne"
    tag_writes }o--|| albums : "concerne (optionnel)"
    tag_writes }o--|| tracks : "concerne (optionnel)"

    artists {
        INTEGER id PK
        TEXT nom
        TEXT mbid UK
        INTEGER n_albums
    }
    albums {
        INTEGER id PK
        INTEGER artist_id FK
        TEXT titre
        TEXT annee
        TEXT genre
        TEXT mbid
        TEXT statut
        TEXT dossier
        TEXT chemin_pochette
        INTEGER n_pistes
        REAL duree_totale
    }
    issues {
        INTEGER id PK
        TEXT type
        TEXT statut
        INTEGER album_id FK
        INTEGER track_id FK
        TEXT action
    }
    tracks {
        INTEGER id PK
        INTEGER album_id FK
        TEXT titre
        INTEGER num_piste
        INTEGER num_disque
        TEXT annee
        TEXT genre
        TEXT compositeur
        INTEGER duree_ms
        TEXT format
        INTEGER sample_rate
        INTEGER bit_depth
        REAL lra
        REAL lufs
        TEXT chemin
        TEXT hash
        TEXT mbid
        TEXT statut
        INTEGER iso_job_id FK
    }
```

## 2. Tables

### artists
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| nom | TEXT | NOT NULL, UNIQUE | nom « officiel » (tel que validé) |
| mbid | TEXT | UNIQUE, NULL | MusicBrainz Artist ID (D1) |
| n_albums | INTEGER | NOT NULL DEFAULT 0 | dénombré, maintenu par l'indexeur |

> Alias d'artiste : pour v1, les variantes de nom (ex. « Pink Floyd » / « Pink Floyd (The) ») sont résolues par alias **lors de l'enrichissement** (l'utilisateur peut rattacher un artiste existant). La table `artist_aliases` (artist_id, nom, UNIQUE) est créée dès l'init mais alimentée manuellement.

### albums
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| artist_id | INTEGER | FK artists, NULL | NULL = artiste non résolu (quarantaine) |
| titre | TEXT | NOT NULL | |
| annee | TEXT | NULL | texte volontairement (périodes comme « 1967–69 » possibles) |
| genre | TEXT | NULL | |
| mbid | TEXT | UNIQUE, NULL | MusicBrainz Release Group ID (D1) |
| statut | TEXT | NOT NULL, CHECK IN ('ok','quarantaine','incomplet','manquant') | « manquant » = dossier supprimé du disque |
| dossier | TEXT | NOT NULL, UNIQUE | chemin absolu du dossier album (source de vérité du positionnement) |
| chemin_pochette | TEXT | NULL | chemin de l'image externe (convention utilisateur) |
| n_pistes | INTEGER | NOT NULL DEFAULT 0 | |
| duree_totale | REAL | NULL | secondes, recalculé par l'indexeur |

### tracks
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| album_id | INTEGER | FK albums, NULL | NULL = piste orpheline (dossier non reconnu comme album) |
| titre | TEXT | NULL | |
| num_piste | INTEGER | NULL | |
| num_disque | INTEGER | NULL | |
| annee | TEXT | NULL | |
| genre | TEXT | NULL | |
| compositeur | TEXT | NULL | |
| duree_ms | INTEGER | NULL | lue par `mutagen` |
| format | TEXT | NOT NULL | 'wav' / 'flac' / 'dsf' |
| sample_rate | INTEGER | NULL | Hz |
| bit_depth | INTEGER | NULL | FLAC/WAV (absente pour DSF : DSD 2,8/5,6/11,2 MHz, stockée dans `dsd_rate`) |
| dsd_rate | INTEGER | NULL | kHz, uniquement DSF |
| chemin | TEXT | NOT NULL, UNIQUE | chemin absolu (source de vérité) |
| hash | TEXT | NULL | SHA-256 tronqué (64 hex) pour les doublons (D6) — calculé par job, pas pendant le scan |
| lra | REAL | NULL | Dynamic Range mesuré, LRA (norme R128 EBU), dB — calculé par job de mesure (décodage via `ffmpeg`, DSD→PCM inclus) |
| lufs | REAL | NULL | Loudness intégrée (LUFS, R128), calculé par le même job que `lra` |
| mbid | TEXT | NULL | MusicBrainz Track ID (D1) |
| statut | TEXT | NOT NULL, CHECK IN ('ok','quarantaine','incomplet','manquant') | |
| iso_job_id | INTEGER | FK iso_jobs, NULL | si la piste vient d'une extraction |

### images
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| album_id | INTEGER | FK albums, UNIQUE, NULL | NULL = image orpheline |
| chemin | TEXT | NOT NULL, UNIQUE | jpg/png détectée dans un dossier album |
| largeur | INTEGER | NULL | lue à l'indexation |
| hauteur | INTEGER | NULL | |

Convention retenue (utilisateur) : une image nommée d'après l'album dans le dossier de l'album. L'indexeur associe à l'album toute image jpg/png du dossier racine de l'album ; plusieurs images dans un même dossier → toutes associées, la première par nom de fichier devient la pochette affichée, l'anomalie apparaît dans la vue F7.

### iso_files
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| chemin | TEXT | NOT NULL, UNIQUE | n'importe où sous `Music/` (D9) |
| taille | INTEGER | NOT NULL | |
| in_depot | INTEGER | NOT NULL DEFAULT 0 | 1 si dans `Music/_depot_iso/` |
| statut | TEXT | NOT NULL, CHECK IN ('detecte','en_cours','extraite','conservee','manquante') | « extraite » = ISO supprimé après vérification (D4) |

### iso_jobs
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| iso_id | INTEGER | FK iso_files, UNIQUE | |
| statut | TEXT | NOT NULL, CHECK IN ('attente','en_cours','verif_integrite','validation_humaine','terminee','echec','suspendue') | |
| demarree_le | TEXT | NULL | ISO 8601 UTC |
| terminee_le | TEXT | NULL | |
| dossier_destination | TEXT | NULL | `Music/_a_classer/...` (D5) |
| pistes_expectees | INTEGER | NULL | issues du TOC |
| pistes_ecrites | INTEGER | NOT NULL DEFAULT 0 | compteur de progression |
| iso_supprime | INTEGER | NOT NULL DEFAULT 0 | 1 = supprimé, 0 = conservé (D4) |
| detail | TEXT | NULL | dernier message de progression / raison d'échec |

Reprise après interruption (F8.6) : au démarrage, un job `en_cours` ou `suspendue` est relancé ; les fichiers DSF déjà présents dans `dossier_destination` sont comptés comme écrits.

### tag_writes (journal, D7)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| quand | TEXT | NOT NULL | ISO 8601 UTC |
| entite_type | TEXT | NOT NULL, CHECK IN ('album','piste') | |
| entite_id | INTEGER | NOT NULL | albums.id ou tracks.id |
| champ | TEXT | NOT NULL | |
| ancienne_valeur | TEXT | NULL | |
| nouvelle_valeur | TEXT | NULL | |
| source | TEXT | NOT NULL, CHECK IN ('manuel','musicbrainz','import') | |
| chemin_fichier | TEXT | NOT NULL | chemin au moment de l'écriture (traçabilité si le fichier change de statut) |

Table append-only, jamais purgée. Volume estimé : négligeable (quelques lignes par album enrichi).

### enrich_candidates (F9)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| album_id | INTEGER | FK albums, NOT NULL | |
| mbid | TEXT | NOT NULL | candidat Release Group |
| score | REAL | NOT NULL | confiance du matching (0–1) |
| proposition | TEXT | NOT NULL | JSON : tous les champs proposés {artiste, titre, annee, genre, compositeur, pistes:[{titre, num, duree, mbid}], pochette_url} |
| statut | TEXT | NOT NULL, CHECK IN ('en_attente','valide','rejete','obsolete') | « obsolete » = remplacé par une nouvelle recherche |
| cree_le | TEXT | NOT NULL | |

Une seule ligne `en_attente` ou `valide` par album à la fois (contrainte partiale : `CREATE UNIQUE INDEX ... WHERE statut IN ('en_attente','valide')`).

### issues (F10, D11)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| type | TEXT | NOT NULL, CHECK IN ('doublon','orphelin','quarantaine','doute_iso','anomalie') | |
| statut | TEXT | NOT NULL, CHECK IN ('ouvert','en_cours','resolu'), DEFAULT 'ouvert' | |
| description | TEXT | NOT NULL | |
| album_id | INTEGER | FK albums, NULL | entité principale concernée |
| track_id | INTEGER | FK tracks, NULL | (piste concernée, ex. doublon) |
| autres_tracks | TEXT | NULL | JSON : ids des pistes de l'autre côté d'un doublon |
| proposition | TEXT | NULL | JSON : comparaison affichée (format_echantillonnage, lra, lufs, duree, completude_tags) — voir spec F10/D11 |
| action | TEXT | NULL, CHECK IN ('conserver_a','conserver_b','exclure_catalogue','corbeille','supprimer','ignorer') NULL tant que non résolue | NULL tant que non résolue |
| cree_le | TEXT | NOT NULL | |
| resolu_le | TEXT | NULL | horodatage de la résolution |

Une issue ouverte par entité et par type (contrainte partiale `UNIQUE(type, album_id, track_id) WHERE statut != 'resolu'`). Les résolutions sont **aussi** tracées dans `tag_writes` quand elles modifient catalogue/tags.

Règle D11 : aucune action `supprimer`/`corbeille` n'est exécutée sans statut `en_cours` + action choisie par l'utilisateur. La « suppression » = déplacement vers `Music/_corbeille/` (jamais de purge disque par l'application).

### mb_cache (cache réseau)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| cle | TEXT | PK | ex. `release_group:<mbid>`, `lookup:artist:<h1>:<h2>` |
| payload | TEXT | NOT NULL | JSON brut de la réponse API |
| recu_le | TEXT | NOT NULL | purgé après 30 jours, uniquement en cas de disque plein |

### job_queue (file de jobs)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| type | TEXT | NOT NULL, CHECK IN ('extraction_iso','hash_piste','scan','autre') | |
| cible | TEXT | NOT NULL | ex. iso_files.id |
| statut | TEXT | NOT NULL, CHECK IN ('en_attente','en_cours','fait','annule','erreur') | |
| details | TEXT | NULL | JSON |
| cree_le / demarree_le / terminee_le | TEXT | NULL | |

Séquentielle par construction : le worker ne prend la prochaine tâche que si aucune n'est `en_cours` (contrainte appliquée par verrou applicatif, pas par le schéma).

### scan_state
| Colonne | Type | Note |
|---|---|---|
| cle | TEXT PK | ex. `last_full_scan`, `incremental_cursor` |
| valeur | TEXT | horodatage ISO 8601 / JSON du point d'avancement |

### params
| Colonne | Type | Note |
|---|---|---|
| cle | TEXT PK | clé unique |
| valeur | TEXT | valeur JSON |

Clés prévues : `conserver_iso` (bool, D4), `depot_iso` (chemin, D9), `quarantaine` (chemin, D5), `lms_rescan_fait` (bool, réinitialisé à false après tout job ISO / lot de tags, D10), `user_agent` (string, identifiant MusicBrainz).

## 3. Index

| Index | Table | Justification |
|---|---|---|
| `idx_tracks_album` | tracks(album_id) | arborescence, pages album |
| `idx_tracks_statut` | tracks(statut) | filtres catalogue |
| `idx_artists_mbid` | artists(mbid) | résolution D1 |
| `idx_albums_mbid` | albums(mbid) | résolution D1 |
| `idx_albums_statut` | albums(statut) | vue quarantaine, vue incomplets |
| `idx_albums_genre` | albums(genre) | navigation premier niveau |
| `idx_iso_statut` | iso_files(statut) | vue ISO |
| `idx_jobs_statut` | job_queue(statut) | worker |
| `idx_tagwrites_entite` | tag_writes(entite_type, entite_id) | historique d'un album/piste |
| FTS (ci-dessous) | tracks, albums, artists | recherche F3 |

## 4. Recherche plein texte (F3)

Table FTS5 virtuelles : `tracks_fts(titre, compositeur)` et `albums_fts(titre)` et `artists_fts(nom)`, alimentées par des déclencheurs SQLite sur INSERT/UPDATE/DELETE des tables mères. Analyse `unicode61` avec `remove_diacritics=2` (les accents n'empêchent pas un match). Filtres combinés (genre, année, statut, format) appliqués en SQL sur les tables mères, le FTS ne fait que la sélection plein texte. Objectif < 1 s sur 30 000 pistes : FTS5 le garantit largement.

## 5. Statuts — sémantique

| Statut | Définition | Transition |
|---|---|---|
| `ok` | fichier présent, tags présents, non en quarantaine | indexeur / sortie de quarantaine |
| `quarantaine` | piste extraite d'un ISO non encore validée (D5) | indexeur → enrichissement validé (F9.6) |
| `incomplet` | fichier présent, tags partiellement vides | indexeur → enrichissement ou édition |
| `manquant` | entrée de base sans fichier sur disque | indexeur → F7 (ré-indexation ou action utilisateur) |

Le statut « incomplet » est calculé par l'indexeur sur un seuil : un champ parmi artiste/titre/année/pochette manquant à l'album, ou titre/piste manquant sur la piste.

## 6. Migrations

Migrations numérotées en Python (`src/mlm/db/migrations/0001_init.sql`, `0002_...`), appliquées à l'ouverture de la base, version stockée dans `sqlite_master` (`user_version`). La base étant reconstruisible, aucune migration n'est irréversible par conception ; aucune purge de `tag_writes` n'est prévue.

## 7. Sauvegarde et restauration

- **Sauvegarde** : `sqlite3 /data/mlm.db ".backup /data/backups/mlm-AAAA-MM-JJ.db"` quotidien (conteneur cron ou `--restart` + job applicatif au boot), rétention 7 jours (les plus anciens sont supprimés par le conteneur)
- **Restauration** : copier le fichier de sauvegarde sur `/data/mlm.db`, redémarrer le conteneur. Les chemins absolus étant stockés en base, la restauration sur un autre chemin de volume nécessite un rescan complet (fonctionnalité prévue : `POST /api/admin/reindex`)
- **Intégrité** : `PRAGMA integrity_check` exécuté à chaque boot, résultat dans le log
- **Limite connue** : le journal `tag_writes` n'existe qu'en base — une sauvegarde récente (7 jours) est le filet de sécurité, documenté dans la doc utilisateur (phase 6)
