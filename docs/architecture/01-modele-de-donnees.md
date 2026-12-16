# 01 — Modèle de données (SQLite) — état réel

Base SQLite unique : `/home/philippe/mlm/data/mlm.db` sur l'hôte, montée `/data/mlm.db`
dans le conteneur (volume dédié, séparé du volume musique). La base est
**entièrement reconstruisible** par un rescan complet du disque — c'est un cache
riche, pas une archive : la source de vérité des métadonnées, ce sont les fichiers.

Pragmas par connexion (`db.connect()`) : `timeout=30` (attente sur verrou, vague 1),
`journal_mode=WAL`, `synchronous=NORMAL`, `row_factory=Row`.
**`foreign_keys` n'est pas activé** (défaut SQLite) : les contraintes REFERENCES
existent dans le schéma pour documentation, la cohérence référentielle est garantie
par l'application (voir §6, dette connue).

Convention de chemins : la base stocke les chemins **avec préfixe hôte**
(`/media/philippe/ExtDisk/Music/...`) ; le conteneur traduit vers son point de
montage (`/music/...`) via `db.container_path()` (préfixe configurable par
`MLM_MUSIC_HOST_PREFIX`).

## 1. Diagramme entités-relations

```mermaid
erDiagram
    artists ||--o{ albums : "contient"
    artists ||--o{ artist_aliases : "variantes"
    albums ||--o{ tracks : "contient"
    albums ||--o| images : "a une pochette"
    iso_files ||--o{ iso_jobs : "extraite par"
    iso_jobs ||--o{ tracks : "produit (iso_job_id)"
    albums ||--o{ enrich_candidates : "propose"
    albums ||--o{ issues : "concerne"
    tracks ||--o{ issues : "concerne"

    artists {
        INTEGER id PK
        TEXT nom UNIQUE
        TEXT mbid UNIQUE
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
        TEXT dossier UNIQUE
        TEXT chemin_pochette
        INTEGER n_pistes
        REAL duree_totale
        INTEGER enrich_exclu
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
        INTEGER dsd_rate
        REAL lra
        REAL lufs
        TEXT chemin UNIQUE
        TEXT hash
        TEXT mbid
        TEXT statut
        INTEGER iso_job_id FK
    }
```

## 2. Tables (schéma réel, relevé production)

### artists
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| nom | TEXT | NOT NULL UNIQUE | |
| mbid | TEXT | UNIQUE | MusicBrainz Artist ID (D1) |
| n_albums | INTEGER | NOT NULL DEFAULT 0 | **non maintenu** — la vue artiste le calcule dans la requête (vague 1, P1.7b) ; la colonne est conservée pour compatibilité |

### artist_aliases
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| artist_id | INTEGER | REFERENCES artists(id) | |
| nom | TEXT | NOT NULL UNIQUE | |

Créée à l'init, non alimentée par l'application (réservée à un rapprochement manuel
d'artistes — hors périmètre actuel).

### albums
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| artist_id | INTEGER | REFERENCES artists(id), NULL | NULL = artiste non résolu |
| titre | TEXT | NOT NULL | |
| annee | TEXT | NULL | texte volontairement (« 1967–69 » possible) |
| genre | TEXT | NULL | |
| mbid | TEXT | NULL | Release Group ID (D1) — **non unique** depuis la vague 1 (P1.7a : deux albums peuvent référencer la même release) |
| statut | TEXT | NOT NULL, CHECK IN ('ok','quarantaine','incomplet','manquant') | |
| dossier | TEXT | NOT NULL UNIQUE | chemin absolu hôte — source de vérité du positionnement |
| chemin_pochette | TEXT | NULL | image externe (convention utilisateur) |
| n_pistes | INTEGER | NOT NULL DEFAULT 0 | maintenu par l'indexateur / la résolution de litiges |
| duree_totale | REAL | NULL | **secondes** (vague 1 P0.3 : le filtre d'affichage est dédié) |
| enrich_exclu | INTEGER | NOT NULL DEFAULT 0 | « album laissé tel quel » : exclu de la liste d'enrichissement, sans aucune écriture fichier, réversible (bouton « Réinclure ») |

### tracks
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| album_id | INTEGER | REFERENCES albums(id) | NULL = piste orpheline |
| titre, annee, genre, compositeur | TEXT | NULL | |
| num_piste, num_disque | INTEGER | NULL | |
| duree_ms | INTEGER | NULL | lue par `mutagen` |
| format | TEXT | NOT NULL | 'wav' / 'flac' / 'dsf' |
| sample_rate | INTEGER | NULL | Hz (PCM) |
| bit_depth | INTEGER | NULL | PCM (absente pour DSF) |
| dsd_rate | INTEGER | NULL | **kHz** — DSD64 = 2822, DSD128 = 5644, DSD256 = 11289 (vague 1 : stocké en kHz, l'affichage est tolérant aux arrondis) |
| lra | REAL | NULL | Dynamic Range (LRA, R128 EBU, dB) — job de mesure (ffmpeg ebur128, DSD→PCM) |
| lufs | REAL | NULL | Loudness intégrée (LUFS) — même job |
| chemin | TEXT | NOT NULL UNIQUE | chemin absolu hôte |
| mtime | REAL | NULL | mtime du fichier (epoch) — détection de modification du scan rapide (migration indexation A/B) |
| taille | INTEGER | NULL | taille du fichier (octets) — idem |
| hash | TEXT | NULL | SHA-256 tronqué (64 hex) — job, pas le scan |
| mbid | TEXT | NULL | Track ID (D1) |
| statut | TEXT | NOT NULL, CHECK IN ('ok','quarantaine','incomplet','manquant') | |
| iso_job_id | INTEGER | REFERENCES iso_jobs(id) | piste issue d'une extraction (rempli par le module ISO) |

### images
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| album_id | INTEGER | UNIQUE, REFERENCES albums(id) | NULL = image orpheline (litige) |
| chemin | TEXT | NOT NULL UNIQUE | |
| largeur, hauteur | INTEGER | NULL | lues à l'indexation |

Convention : image jpg/png nommée d'après l'album dans le dossier de l'album.
Plusieurs images dans un dossier → toutes associées, la première par nom de
fichier est la pochette affichée, l'anomalie apparaît en litige.

### iso_files
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| chemin | TEXT | NOT NULL UNIQUE | n'importe où sous `Music/` (D9) |
| taille | INTEGER | NOT NULL | |
| in_depot | INTEGER | NOT NULL DEFAULT 0 | 1 si dans `Music/_depot_iso/` |
| statut | TEXT | CHECK IN ('detecte','en_cours','extraite','conservee','manquante') | |

### iso_jobs
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| iso_id | INTEGER | REFERENCES iso_files(id) | **non unique** depuis la vague 1 (P1.3 : re-extraction possible après échec/doute) |
| statut | TEXT | CHECK IN ('attente','en_cours','verif_integrite','validation_humaine','terminee','echec','suspendue') | |
| demarree_le, terminee_le | TEXT | NULL | UTC |
| dossier_destination | TEXT | NULL | `Music/_a_classer/<nom ISO>` (D5) |
| pistes_expectees | INTEGER | NULL | issues du TOC (sacd_extract -P) |
| pistes_ecrites | INTEGER | NOT NULL DEFAULT 0 | |
| iso_supprime | INTEGER | NOT NULL DEFAULT 0 | D4 |
| detail | TEXT | NULL | dernier message / raison d'échec |

Reprise après interruption : au démarrage, les jobs `en_cours` de **toutes**
les tables de jobs sont passés en `echec` (vague 1, P1.2) — pas de re-lancement
automatique de l'extraction (décision pragmatique : re-cliquer « Extraire » est
sûr, la reprise d'écriture est gérée par sacd_extract qui réécrit au même nom).

### tag_writes (journal, D7)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| quand | TEXT | NOT NULL | UTC |
| entite_type | TEXT | CHECK IN ('album','piste') | |
| entite_id | INTEGER | NOT NULL | |
| champ | TEXT | NOT NULL | |
| ancienne_valeur, nouvelle_valeur | TEXT | NULL | |
| source | TEXT | CHECK IN ('manuel','musicbrainz','import') | |
| chemin_fichier | TEXT | NOT NULL | au moment de l'écriture |

Append-only, jamais purgée. **Source de vérité du « quoi a été écrit »** — les
logs applicatifs (doc 03 §6) ne la dupliquent pas : ils traquent les événements
et les échecs. L'annulation (vue Journal) réécrit l'ancienne valeur et est
elle-même journalisée.

### enrich_candidates (F9)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| album_id | INTEGER | NOT NULL, REFERENCES albums(id) | |
| mbid | TEXT | NOT NULL | candidat Release Group |
| score | REAL | NOT NULL | confiance du matching (0–100) |
| proposition | TEXT | NOT NULL | JSON : tous les champs proposés + `pochette_url` |
| statut | TEXT | CHECK IN ('en_attente','valide','rejete','obsolete') | |
| cree_le | TEXT | NOT NULL | |

Index partiel : **un seul candidat `valide` par album**
(`idx_enrich_uniq ... WHERE statut='valide'`) — plusieurs `en_attente` sont permis
(matching ambigü : l'humain choisit). Re-recherche → les anciens candidats
`valide` passent en `obsolete` (jamais supprimés, D11).

### issues (F10, D11)
| Colonne | Type | Contrainte | Note |
|---|---|---|---|
| id | INTEGER | PK AUTOINCREMENT | |
| type | TEXT | CHECK IN ('doublon','orphelin','quarantaine','doute_iso','anomalie') | |
| statut | TEXT | DEFAULT 'ouvert', CHECK IN ('ouvert','en_cours','resolu') | |
| description | TEXT | NOT NULL | |
| album_id / track_id | INTEGER | NULL, FK | entités concernées |
| autres_tracks | TEXT | NULL | JSON : ids de l'autre côté d'un doublon |
| proposition | TEXT | NULL | JSON : comparaison affichée (format d'échantillonnage, LRA, LUFS, durée, complétude des tags) |
| action | TEXT | CHECK IN ('conserver_a','conserver_b','exclure_catalogue','corbeille','supprimer','ignorer') | NULL tant que non résolue |
| cree_le / resolu_le | TEXT | NOT NULL / NULL | |

Index partiel : une issue ouverte par (type, album_id, track_id).
Règle D11 : `corbeille`/`supprimer` = **déplacement vers `Music/_corbeille/`**
(jamais de purge disque par l'application) ; la purge réelle
(`/corbeille/purge`, 409 tant qu'un litige est ouvert) est l'unique suppression
définitive et exige une confirmation explicite.

### settings
| Colonne | Type | Note |
|---|---|---|
| cle | TEXT PK | `keep_iso` (D4), `rescan_demande`, `rescan_ack` (D10), `scan_last_rapide`, `scan_last_complet` (indexation A/B) |
| valeur | TEXT | |

Création paresseuse idempotente dans `db.connect()`.

### jobs (jobs génériques : hash, mesure LRA)
| Colonne | Type | Note |
|---|---|---|
| id | INTEGER PK | |
| type | TEXT | `hash` / `mesure` |
| statut | TEXT | CHECK IN ('en_cours','terminee','echec') |
| total / fait | INTEGER | progression |
| detail | TEXT | dernier fichier traité / raison d'échec |
| cree_le / fini_le | TEXT | UTC |

Création paresseuse idempotente. Séquentiel par type (refus si un job du même
type est `en_cours`).

## 3. Index (réels)

| Index | Table / définition | Justification |
|---|---|---|
| idx_tracks_album | tracks(album_id) | arborescence, pages album |
| idx_tracks_format | tracks(format) | filtres recherche |
| idx_tracks_hash | tracks(hash) | analyse doublons (vague 2, P3.3) |
| idx_tracks_statut | tracks(statut) | vues statuts (vague 2, P3.3) |
| idx_images_chemin | images(chemin) | indexation incrémentale |
| idx_issues_uniq | issues(type, album_id, track_id) WHERE statut != 'resolu' | unicité des litiges ouverts |
| idx_issues_statut_type | issues(statut, type) | vue litiges (vague 2, P3.3) |
| idx_issues_album | issues(album_id) | vues album (vague 2, P3.3) |
| idx_tag_writes_quand | tag_writes(quand) | vue journal (vague 2, P3.3) |
| idx_enrich_uniq | enrich_candidates(album_id) WHERE statut='valide' | un valide par album |

## 4. Recherche (F3)

Recherche plein texte par **LIKE paramétré** sur titre/compositeur/artiste/album
+ filtres combinés (genre, format, statut, année) — mesures de l'audit :
quelques dizaines de ms sur 28 000 pistes, objectif « < 1 s » largement tenu.
**FTS5 est une option d'évolution** (décision du commanditaire, vague 3) : à
réévaluer si la bibliothèque triple ou si la recherche devient interactive à
haute fréquence ; le coût principal serait la synchronisation de l'index à
chaque écriture, pas la recherche elle-même.

## 5. Statuts — sémantique

| Statut | Définition | Passage |
|---|---|---|
| `ok` | fichier présent, champs essentiels présents, hors quarantaine | indexateur / édition / sortie de quarantaine |
| `quarantaine` | piste extraite d'un ISO non encore validée (D5) | extraction → enrichissement validé |
| `incomplet` | tags partiellement vides | indexateur → enrichissement ou édition |
| `manquant` | entrée de base sans fichier sur disque | indexation incrémentale → F7 |

Le recalcul est centralisé (`_statut_piste` / `_statut_album`) : toute mutation
(édition, enrichissement, résolution de litige, sortie de quarantaine) recalcule
au lieu d'écrire un statut à la main (vague 1, P1.6).

## 6. Migrations — mécanisme réel

Pas de fichiers numérotés : les migrations sont **paresseuses et idempotentes,
dans `db.connect()`** (exécution au premier accès après chaque déploiement).
Inventaire historique : création `settings`/`jobs` (phases 4/6), index partiel
`enrich_candidates` (phase 5), colonne `albums.enrich_exclu`, levée des UNIQUE
`iso_jobs.iso_id` et `albums.mbid` + reconstruction des tables (vague 1, P1.3/P1.7a),
index des requêtes lourdes (vague 2, P3.3).

**Dette connue (documentée, non bloquante)** :
- `foreign_keys` OFF : la cohérence référentielle repose sur l'application
- les colonnes REFERENCES de tracks/images/issues/enrich_candidates pointent
  littéralement `albums_old` (artefact de la reconstruction vague 1 : le
  RENAME→CREATE→INSERT a figé l'ancienne référence) — inoffensif avec
  `foreign_keys` OFF, à assainir par une reconstruction propre au prochain
  déploiement majeur
- `artists.n_albums` : colonne non maintenue (vue qui calcule)

## 7. Sauvegarde et restauration

- **Sauvegarde** : cron hôte **mensuel** le 1er du mois à 04h00
  (`0 4 1 * * /home/philippe/mlm/bin/backup.sh`) : `sqlite3 .backup` (méthode
  sûre sur base WAL), vérification `integrity_check` + comptage des pistes,
  **rétention 12** (≈ 12 mois, ~135 Mo), log dans `/home/philippe/mlm/backups/backup.log`.
  Décision du commanditaire : mensuel (pas quotidien).
- **Restauration** : `cp backup.db mlm.db` (+ WAL/SHM), `docker compose restart`
  dans `/home/philippe/mlm/`. La base étant reconstruisible par rescan, une
  restauration sur des chemins de volumes différents rend un rescan complet
  nécessaire.
- **Limite connue** : `tag_writes` (D7) n'existe qu'en base — la sauvegarde
  mensuelle est le filet de sécurité du journal.
