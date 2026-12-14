# Note de cadrage — Music-Library-Manager (v6)

## 1. Contexte et objectif

Application web monousers de gestion d'une bibliothèque musicale hébergée sur un serveur Linux : indexation, métadonnées, extraction des ISO SACD et enrichissement des métadonnées. La lecture est assurée par Lyrion Music Server (LMS) : l'application ne stocke ni ne diffuse d'audio.

Bibliothèque : ~2 300 albums (estimation 15 000–30 000 pistes), formats WAV, FLAC, DSF, plus des ISO SACD à extraire.

## 2. Contraintes et hypothèses

**Établi :**
- Serveur Linux, accès direct au disque, un seul conteneur Docker
- Pas d'accès public : exposition limitée au réseau privé du serveur (LAN, `8080`), protégée par mot de passe unique ; tunnel SSH possible en parallèle
- Monousers, authentification par mot de passe unique (variable `MLM_PASSWORD`, session 7 jours), hors périmètre RGPD
- Structure existante `Music/Genre/Artiste/Album` conservée : **aucun fichier existant n'est renommé ni déplacé**
- Pochette d'album : fichier jpg/png nommé d'après l'album, dans le dossier de l'album
- Rescan LMS : manuel, déclenché par l'utilisateur après modifications (D10)
- Pas de fichiers compagnons `.meta` pour les DSF
- ISO : SACD uniquement ; détection sur tout l'arbre `Music/` + dossier de dépôt dédié (D9)

**Hypothèses à valider en phase 0 :**
- Sortie internet (HTTPS) du serveur vers musicbrainz.org
- Politique de tags WAV : hypothèse retenue (écriture en chunk ID3v2, BEXT seulement s'il existe déjà), validée par un audit d'un échantillon de fichiers (D8)
- Nombre exact de pistes pour le dimensionnement

## 3. Périmètre fonctionnel

| # | Fonctionnalité |
|---|---|
| F1 | Indexation : scan initial + incrémental (pistes WAV/FLAC/DSF, ISO, images) ; les pistes en quarantaine sont indexées avec leur statut |
| F2 | Catalogue : arbre Artiste → Album → Piste, genres, années, statuts (ok / quarantaine / incomplet) |
| F3 | Recherche plein texte + filtres combinés |
| F4 | Édition des métadonnées et pochettes (simple et en masse), journal des écritures (D7) |
| F5 | ~~Renommage/déplacement~~ — **supprimé du périmètre**, sauf le déplacement de sortie de quarantaine (F8) |
| F6 | Import : dossiers surveillés (dont le dossier de dépôt ISO, D9), indexation automatique des nouveaux fichiers |
| F7 | Doublons et orphelins : rapport + actions proposées validées une à une (D6, D11) |
| F8 | Extraction SACD ISO → DSF avec quarantaine (D4, D5) — spec §8 |
| F9 | Enrichissement MusicBrainz avec validation humaine (D1–D3) — spec §9 |
| F10 | **Vue des litiges** : file centralisée de tout ce qui demande une décision humaine (doublons, orphelins, dossiers en attente de classement, doutes d'extraction ISO, anomalies détectées) — spec §10 |

## 4. Décisions clés

| # | Décision | Choix retenu |
|---|---|---|
| D1 | Identifiants MusicBrainz | Stockés dans les tags des fichiers (`MUSICBRAINZ_ALBUMID`/`_RECID`/`_TRKID`) et dans la base |
| D2 | Champs d'enrichissement | Tous les champs manquants (artiste, album, année, genre, liste des pistes, compositeur, pochette) |
| D3 | Pochettes | JPEG ~1000 px, nommée d'après l'album, dans le dossier album |
| D4 | ISO après extraction | Supprimés après vérification d'intégrité réussie ; **en cas de doute, validation humaine avant suppression** ; paramètre global « conserver les ISO » disponible |
| D5 | Pistes extraites | Quarantaine dans `Music/_a_classer/` jusqu'à validation des métadonnées, puis déplacement dans l'arbre (seul déplacement autorisé par l'application) |
| D6 | Doublons | Hash exact + formats mixtes ; rapport + actions proposées (exclure, supprimer) validées une à une |
| D7 | Écritures de tags | Toujours journalisées (entité, champ, ancienne → nouvelle valeur, source, horodatage) |
| D8 | Politique de tags WAV | Hypothèse retenue : écriture en chunk ID3v2 ; BEXT utilisé seulement s'il existe déjà. L'audit d'un échantillon en phase 0 confirme ou corrige |
| D9 | Détection des ISO | Couvre tout l'arbre `Music/` + dossier de dépôt dédié `Music/_depot_iso/` pour les nouveaux ISO à extraire ; après extraction, l'ISO est traité comme les autres (supprimé ou conservé selon D4) et le dossier de dépôt reste vide |
| D10 | Rescan LMS | Manuel, à la charge de l'utilisateur ; aucune automatisation dans ce périmètre. L'API LMS est une **extension future possible**, hors périmètre |
| D11 | Suppression de fichiers | **Aucune suppression sans validation humaine** : l'application propose (exclure du catalogue, déplacer vers une corbeille, supprimer), l'utilisateur tranche un à un dans la vue des litiges (F10). Les doublons sont résolus en gardant la meilleure version, choisie par l'utilisateur (comparaison affichée : **format d'échantillonnage, Dynamic Range mesuré (LRA R128),** durée, complétude des tags) |

## 5. Architecture

```mermaid
flowchart TD
    U["Navigateur (tunnel SSH / réseau local)"] --> API["FastAPI + SQLite (conteneur Docker)"]
    API --> JOB["File de jobs (extraction ISO, lots d'enrichissement)"]
    JOB --> SE["sacd_extract"]
    API --> FS["Music/Genre/Artiste/Album + Music/_a_classer + Music/_depot_iso (WAV, FLAC, DSF, ISO, images)"]
    API -->|"HTTPS sortant"| MB["API MusicBrainz + Cover Art Archive"]
    API -.->|"rescan manuel après modifications"| LMS["Lyrion Music Server"]
```

Un seul conteneur (Python, `mutagen`, `sacd_extract`), file de jobs séquentielle (un job à la fois pour éviter les conflits d'écriture), exposition LAN protégée par mot de passe (docs/rapports/lan-access.md).

## 6. Modèle de données (brouillon)

- **artists** : id, nom, alias, mbid
- **albums** : id, artiste, titre, année, genre, mbid, chemin de la pochette, statut (ok / quarantaine / incomplet)
- **tracks** : id, album, titre, n° piste, n° disque, année, genre, compositeur, durée, format, échantillonnage, profondeur, chemin, hash, mbid, statut
- **iso_jobs** : id, chemin de l'ISO, statut, dates, dossier de destination, ISO supprimé (oui/non)
- **tag_writes** : id, horodatage, entité (album/piste), champ, ancienne valeur, nouvelle valeur, source (manuel / MusicBrainz)
- **enrich_candidates** : id, album, mbid candidat, score de confiance, champs proposés, statut (en attente / validé / rejeté)
- **issues** : id, type (doublon / orphelin / quarantaine / doute_iso / anomalie), description, entités concernées, statut (ouvert / en cours / résolu), action de résolution, journal de résolution

## 7. Politique de tags par format

| Format | Standard d'écriture | Pochette | MBID |
|---|---|---|---|
| FLAC | Vorbis Comments | Block picture intégrée | `MUSICBRAINZ_ALBUMID`/`_RECID`/`_TRKID` |
| WAV | Chunk ID3v2 (hypothèse D8, confirmée par l'audit phase 0) ; BEXT seulement s'il existe déjà | Chunk ID3 (APIC) | Chunk ID3 (TXXX) |
| DSF | Frames ID3v2 dans le chunk `META` (supporté par `mutagen`, vérifié) | Frame APIC | Frame TXXX |

Règle générale : en cas de blocs de tags multiples incohérents, priorité documentée par format (fixée en phase 0 après audit).

## 8. Module ISO (F8) — spécification

1. **Détection** : fichiers `.iso` détectés sur tout l'arbre `Music/`, y compris le dossier de dépôt dédié `Music/_depot_iso/` (D9) ; liste dans une vue dédiée
2. **Job d'extraction** : `sacd_extract`, sortie DSD native en `.dsf` ; **vérification d'espace disque avant démarrage** (un album DSF extrait pèse 2 à 3 fois l'ISO)
3. **Destination** : `Music/_a_classer/<Artiste ou nom de l'ISO>/<Album ou nom de l'ISO>/NN - Titre.dsf` (noms issus du TOC de l'ISO)
4. **Vérification d'intégrité** : nombre de pistes = TOC, en-têtes DSF lisibles, tailles cohérentes
5. **Suppression de l'ISO** : uniquement après vérification réussie (D4) ; **en cas de doute, validation humaine avant suppression** ; paramètre global « conserver les ISO » disponible
6. **Reprise après interruption** : les pistes déjà écrites sont détectées à la relance, pas de doublon
7. **Suite** : les pistes entrent au catalogue avec statut « quarantaine » et alimentent la file d'enrichissement F9

## 9. Module MusicBrainz (F9) — spécification

1. **Détection** : albums incomplets (artiste, album, année, pistes, durée, pochette manquants) + albums en quarantaine
2. **Matching** : MBID existant → recherche directe ; sinon artiste + titre d'album ; sinon noms de fichiers. Plusieurs candidats possibles avec score de confiance
3. **Validation** : affichage côte à côte (données actuelles vs proposition), diff champ par champ, **sélection par champ**, validation album par album ou par lot. **Aucune écriture automatique**
4. **Écriture** : tous les champs manquants acceptés (D2) + MBID dans les tags (D1) + journal (D7)
5. **Pochette** : téléchargement depuis Cover Art Archive en JPEG ~1000 px, nommée d'après l'album, dans le dossier album (D3)
6. **Sortie de quarantaine** : après validation, l'album est déplacé de `Music/_a_classer/` vers `Music/<Genre>/Artiste/Album` (genre issu de l'enrichissement, repli « Divers ») — seul déplacement effectué par l'application
7. **API** : gratuite pour usage non commercial, sans compte, `User-Agent` obligatoire (source : documentation officielle musicbrainz.org, vérifiée)

## 10. Module des litiges (F10) — spécification

Principe directeur (D11) : **tout ce qui demande une décision humaine est regroupé dans une file unique de litiges**, et **aucune suppression de fichier n'est exécutée sans validation**.

1. **Types de litiges** :
   - **Doublons** : pistes dupliquées (hash exact, formats mixtes) ; comparaison côte à côte affichée — **format d'échantillonnage (fréquence, profondeur, DSD/PCM), Dynamic Range mesuré (LRA, norme R128 EBU),** durée, complétude des tags — et choix de la version à conserver ; l'autre passe en corbeille ou reste en place selon décision
   - **Orphelins** : images sans album, pistes sans album, fichiers inclassables
   - **En attente de classement** : albums en quarantaine (`Music/_a_classer/`)
   - **Doutes d'extraction ISO** : vérification d'intégrité incomplète ou ambigue (D4)
   - **Anomalies d'indexation** : fichiers illisibles, tags incohérents
2. **Cycle de vie** : chaque litige a un statut (ouvert → en cours → résolu) et une **action de résolution** (conserver A / conserver B, exclure du catalogue, déplacer vers corbeille, supprimer, ignorer) ; l'utilisateur tranche un à un ; chaque résolution est journalisée
3. **Corbeille** : suppression de fichiers = déplacement vers `Music/_corbeille/` (jamais de suppression directe du disque par l'application) ; **bouton « Purger la corbeille »** présent dans la vue, **inactif tant qu'un litige est ouvert** — il ne devient actif que lorsque la file de litiges est intégralement résolue, et son activation reste confirmée manuellement par l'utilisateur
4. **Visibilité** : compteur de litiges ouverts en permanence dans la navigation (comme le compteur de quarantaine)
5. **Aucune action en masse sans revue** : même pour les litiges de même type

## 11. Exigences non fonctionnelles

- **Performance** : indexation complète de ~20 000 pistes < 5 min ; recherche < 1 s
- **Sauvegarde** : base SQLite + journaux, sauvegarde quotidienne (`sqlite3 .backup`), rétention 7 jours
- **Journalisation** : logs applicatifs + journal des écritures de tags + journal des jobs ISO
- **Disponibilité** : conteneur unique, redémarrage automatique
- **Sécurité** : aucune exposition publique — écoute sur l'interface LAN du serveur uniquement, authentification par mot de passe (session signée 7 jours, cookie HttpOnly), mot de passe stocké hors dépôt (`.env` non versionné)
- **Quarantaine** : compteur d'albums en attente de classement visible en permanence dans le catalogue
- **Rappel LMS** : bannière « rescan LMS à faire » après extraction ISO et après lots de mise à jour de tags (procédure manuelle, D10)

## 12. Feuille de route

| Phase | Contenu | Durée |
|---|---|---|
| 0 | Cadrage final, image Docker, schéma SQLite, audit d'un échantillon de fichiers WAV (D8), vérification de la sortie internet | 1 semaine |
| 1 | Indexation + catalogue lecture seule (pistes, ISO, pochettes, statuts) | 1,5 semaine |
| 2 | Recherche et navigation | 1 semaine |
| 3 | Édition des métadonnées + pochettes + journal des écritures | 1,5 semaine |
| 4 | Module ISO : extraction, quarantaine, vérification d'intégrité, suppression conditionnelle, dossier de dépôt | 1,5 semaine |
| 5 | Module MusicBrainz : matching, diff, validation, écriture, sortie de quarantaine | 2 semaines |
| 6 | Doublons/orphelins, sauvegarde, documentation (dont rappel de rescan LMS) | 1 semaine |

**Total : ~9,5 semaines**, MVP consultable dès la fin de la phase 1.

## 13. Risques

1. **Suppression des ISO (D4)** : perte de la source d'origine DSD en cas de corruption ultérieure d'un fichier extrait — mitigation : vérification d'intégrité systématique avant suppression, validation humaine en cas de doute, paramètre « conserver les ISO ». *Décision confirmée par le commanditaire*
2. **Faux positifs du matching** : validation humaine systématique, diff champ par champ, jamais d'application en masse sans revue
3. **Couverture MusicBrainz incomplète** : lives, compilations régionales, enregistrements rares — l'application doit pouvoir laisser un album « sans candidat »
4. **Quarantaine oubliée** : compteur visible en permanence dans le catalogue (albums en attente de classement)
5. **Rescan LMS** : nécessaire après extraction ISO et après lots de mise à jour de tags — rappel affiché + procédure documentée
6. **Espace disque** : vérification avant chaque extraction ISO

## 14. État du cadrage

Toutes les décisions de périmètre sont actées (D1–D11). Le cadrage est **figé** ; il ne subsiste que :

- **Extension future possible** (hors périmètre, à rediscuter plus tard) : automatisation du rescan LMS via l'API de Lyrion Music Server

**Phase 0 — rapport d'audit** (`docs/rapports/audit-phase0.md`) : 29 415 pistes (26 987 FLAC, 2 343 DSF, 85 WAV), 3 374 albums, 4 649 pochettes ; politique WAV confirmée (chunk ID3v2, D8) ; egress MusicBrainz vérifié ; volume `/media/philippe/ExtDisk/Music` (UID 1000) ; **Docker à installer** (prérequis phase 1) ; 0 ISO présent à ce jour ; litige A1 (Tori Amos : doublons 1.xx/2.xx) transmis à la vue des litiges (F10, D11).
