# Note de cadrage v4 — Périmètre définitif

## 1. Changements de périmètre

| Élément | Décision |
|---|---|
| Renommage/déplacement (F5) | **Supprimé** — les fichiers restent dans leur répertoire d'origine, structure `Music/Genre/Artiste/Album` conservée telle quelle |
| Enrichissement des métadonnées (F9) | **Ajouté** — recherche automatique des métadonnées manquantes via MusicBrainz, avec validation avant écriture |
| ISO | **SACD uniquement** → extraction en DSF via `sacd_extract` |

Le journal de renommage réversible n'est plus nécessaire. En revanche, je conserve un **journal des écritures de tags** (quel album, quels champs, quand, ancienne → nouvelle valeur) : c'est votre trace pour annuler une mise à jour de métadonnées maladroite, et cela coûte très peu.

## 2. Périmètre fonctionnel définitif

| # | Fonctionnalité |
|---|---|
| F1 | Indexation : scan initial + incrémental (pistes WAV/FLAC/DSF, ISO, images d'album) |
| F2 | Catalogue : arbre Artiste → Album → Piste, genres, années |
| F3 | Recherche plein texte + filtres combinés |
| F4 | Édition des métadonnées et pochettes (simple et en masse), pochette externe indexée et associée à l'album |
| F6 | Import : dossiers surveillés, indexation automatique des nouveaux fichiers |
| F7 | Doublons et orphelins (pistes dupliquées, images sans album, albums sans image) |
| F8 | Extraction SACD ISO → DSF (jobs asynchrones, reprise après interruption, ISO archivé dans `archive/iso`) |
| F9 | Enrichissement MusicBrainz (détail en section 3) |

## 3. Conception du module F9 — enrichissement avec vérification

C'est le module le plus délicat ; votre exigence de « bonne vérification » est la bonne. Conception retenue :

1. **Détection** : l'application liste les albums incomplets (artiste, album, année, pistes, durée, pochette manquants)
2. **Recherche** : requête MusicBrainz par artiste + titre d'album existants (ou par nom de fichier si les tags sont vides) ; plusieurs candidats possibles si l'album est ambigu (reprises, live, éditions différentes)
3. **Vérification** : pour chaque album, affichage **côte à côte** — vos données actuelles vs proposition MusicBrainz — avec :
   - score de confiance du matching
   - diff champ par champ (seuls les champs manquants ou différents sont surlignés)
   - **sélection par champ** : vous acceptez la liste des pistes mais gardez votre année, par exemple
4. **Validation humaine systématique** : aucune écriture automatique. Vous validez album par album ou par lot, puis les tags sont écrits dans les fichiers (FLAC, WAV, DSF) et le journal d'écriture est alimenté
5. **Pochette** : si l'album n'a pas d'image, proposition de téléchargement depuis Cover Art Archive (associé à MusicBrainz), enregistrée dans le dossier album selon votre convention (nommée d'après l'album)

**Point d'attention** : le serveur doit avoir une **sortie internet** (HTTPS sortant vers musicbrainz.org). À vérifier sur votre configuration réseau.

Rappel des faits vérifiés : l'API MusicBrainz est gratuite pour un usage non commercial, sans compte, avec simplement l'obligation d'envoyer un identifiant `User-Agent` (source : documentation officielle musicbrainz.org, consultée aujourd'hui).

## 4. Architecture définitive

```mermaid
flowchart TD
    U["Navigateur (tunnel SSH / réseau local)"] --> API["FastAPI + SQLite (conteneur Docker)"]
    API --> JOB["File de jobs (extraction ISO, lots d'enrichissement)"]
    JOB --> SE["sacd_extract"]
    API --> FS["Music/Genre/Artiste/Album (WAV, FLAC, DSF, ISO, images)"]
    API -->|"HTTPS sortant"| MB["API MusicBrainz + Cover Art Archive"]
    API -.->|"rescan manuel après modifications"| LMS["Lyrion Music Server"]
```

Inchangé sinon : un seul conteneur, écoute sur `127.0.0.1`, SQLite, image Docker sur mesure (Python, `mutagen`, `sacd_extract`).

## 5. Feuille de route définitive

| Phase | Contenu | Durée |
|---|---|---|
| 0 | Cadrage final, image Docker, schéma SQLite, politique de tags par format, audit d'un échantillon de fichiers, vérification de la sortie internet | 1 semaine |
| 1 | Indexation + catalogue lecture seule (pistes, ISO, pochettes) | 1,5 semaine |
| 2 | Recherche et navigation | 1 semaine |
| 3 | Édition des métadonnées + pochettes + journal d'écriture | 1,5 semaine |
| 4 | Module ISO : extraction SACD→DSF, jobs asynchrones, archivage | 1,5 semaine |
| 5 | Module enrichissement MusicBrainz : matching, diff, validation, écriture | 2 semaines |
| 6 | Doublons/orphelins, sauvegarde SQLite, documentation (dont procédure de rescan LMS) | 1 semaine |

**Total : ~9,5 semaines**, MVP consultable dès la fin de la phase 1.

## 6. Risques et angles morts

1. **Faux positifs du matching** : même titre d'album, artiste différent ou édition différente — c'est pourquoi la validation humaine est systématique et le diff est champ par champ. Ne jamais activer d'application en masse sans revue
2. **Couverture MusicBrainz incomplète** : lives, compilations régionales et enregistrements rares sont parfois absents ou erronés — l'application doit pouvoir laisser un album « sans candidat » sans forcer
3. **Pistes extraites des ISO** : le TOC d'un SACD ISO donne rarement artiste/album complets — les pistes extraites alimenteront directement la file d'enrichissement F9, et le dossier `Genre/Artiste/Album` de destination sera créé avec un genre de repli (`Divers`) tant que les métadonnées ne sont pas confirmées
4. **Rescan LMS** : nécessaire après extraction ISO **et** après lots de mise à jour de tags — rappel affiché par l'application + procédure documentée
5. **Espace disque** : vérification avant chaque extraction ISO (un album DSF extrait pèse 2 à 3 fois l'ISO)
