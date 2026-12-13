# Rapport d'indexation — 13/12/2026

Indexation complète de la bibliothèque exécutée sur le serveur (lecture seule sur les fichiers audio).
Script : [`src/mlm_index.py`](../../src/mlm_index.py) (mutagen 1.48.1, Python 3.12, venv local `~/mlm/idxenv`).
Base générée : `/home/philippe/mlm/library.db` (schéma doc 01 complet, WAL, FK on).

## 1. Chiffres clés

| Indicateur | Valeur |
|---|---|
| Pistes indexées | **28 083** |
| Albums | **2 398** (2 355 ok / 37 incomplets / 6 quarantaine) |
| Artistes | 1 038 |
| FLAC | 25 882 (24 bits : 6 173 / 16 bits : 19 695) |
| DSF | 2 116 (DSD64 : 1 934 / DSD128 : 182) |
| WAV | 85 (24 bits / 48 kHz — Blu-ray Tori Amos) |
| Pochettes externes | 2 389 albums couverts, **9 sans pochette** |
| ISO détectés | 0 |
| Litiges créés | **304** (290 AppleDouble regroupés en 238 litiges par dossier + 14 FLAC corrompus) |
| Durée de l'exécution | ~2,5 min (détection + 28 083 lectures de tags + passe anomalies) |

Couverture des métadonnées lues : FLAC 25 868/25 882 (les 14 manquantes = corrompus),
DSF 2 116/2 116, WAV 85/85 (durée, fréquence, titre, n° piste).

## 2. Anomalies détectées (litiges ouverts)

### 2.1 Fichiers AppleDouble macOS — 2 070 fichiers, 238 dossiers

Fichiers `._*` (métadonnées macOS, 0 à 926 octets) copiés lors de transferts depuis un Mac.
Ils ne contiennent **aucun audio**. 1 332 étaient indexés comme « pistes » dans la 1re passe ;
ils sont désormais exclus du catalogue et regroupés en **238 litiges « anomalie »**
(un par dossier), prêts à être purgés via la vue des litiges (D11 : purge uniquement après
validation humaine, via la corbeille).

11 fichiers `._*` n'ont pas de jumeau dans leur dossier (le fichier réel porte un nom
légèrement différent, ex. casse) — listés dans les litiges.

### 2.2 Fichiers FLAC corrompus — 14 fichiers

Deux albums, 14 fichiers `.flac` (2008–2010) dont le début est zéro et qui ne contiennent
**aucune signature audio connue** (fLaC, RIFF, OggS, WavPack, ID3) sur toute leur taille :

- `Folk/Chris Jones/Moonstruck` — 6 fichiers (03 à 08)
- `Chanson/Claude Nougaro/La note bleue` — 8 fichiers (04 à 11)

Chacun a son propre litige « anomalie » : possible corruption définitive, à re-sourcer
(re-riptage ou ré-acquisition). Sans source d'origine, ces 14 pistes sont perdues.

### 2.3 Album en double série (A1 du rapport d'audit)

`Folk/Tori Amos/2024 - Unrepentant Geraldines (2024 SDE BR Audio 24-48)` : deux séries de
17 pistes WAV (24/48). Décision A1 : doublons à trancher manuellement (comparaison
échantillonnage + LRA) — ce litige sera créé par le module F7 lors de la phase 6.

## 3. Corrections apportées au script pendant l'exécution

| Bug | Correction |
|---|---|
| `Flac`/`Wave` au lieu de `FLAC`/`WAVE` (classes mutagen 1.48) | imports corrigés |
| Frames ID3 `TDRC` renvoyant un objet `ID3TimeStamp` non subscriptable (tous les DSF et WAV) | getter `_txt()` avec conversion `str()` |
| Fichiers `._*` indexés comme pistes et pochettes | exclusion au scan + litiges regroupés |
| Itération de curseur sqlite3 invalidée par un insert dans la boucle (1 litige au lieu de 14) | `fetchall()` |
| Tri des pochettes `str.lower` sur `PosixPath` | `key=lambda p: p.name.lower()` |

## 4. État des lieux pour la suite

- **Docker : non installé** sur le serveur (prérequis phase 1 applicative).
  À installer : `sudo apt-get update && sudo apt-get install -y docker.io`
  puis `sudo usermod -aG docker philippe`.
- Le script `mlm_index.py` devient le noyau du module d'indexation de l'application
  (il sera embarqué dans le conteneur et pointera sur le volume musique).
- La base `library.db` actuelle est un cache reconstruisible : aucun risque si elle est
  régénérée à chaque scan.
- Prochaines étapes : installation Docker, puis développement du MVP (phase 1 :
  catalogue lecture seule sur cette base).
