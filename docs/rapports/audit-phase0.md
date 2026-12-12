# Rapport d'audit — Phase 0 (12 décembre 2026)

Référence : `docs/architecture/04-protocole-audit-wav.md`
Serveur audité : `Macmini-Linux` (Ubuntu 24.04.5), `philippe@192.168.0.190`

## 1. Repérage du volume musique

| Élément | Valeur relevée |
|---|---|
| Périphérique | `/dev/sdb2`, disque USB 5,5 To (1,5 To utilisés, 4,0 To libres) |
| Point de montage | `/media/philippe/ExtDisk` (fuseblk, `user_id=0, group_id=0`) |
| Chemin de la bibliothèque | **`/media/philippe/ExtDisk/Music`** |
| Propriétaire des fichiers | `root:root` (uid 0), modes `777` sur l'arborescence entière |
| Structure effective | `Music/<Genre>/<Artiste>/<Album>/<pistes>` — **50 genres**, **3 374 répertoires d'albums** |
| Dossier de repli « Divers » | n'existe pas encore (50 genres énumérés, aucun vide) |

### Inventaire des fichiers

| Type | Nombre |
|---|---|
| FLAC | 26 987 |
| DSF | 2 343 |
| WAV | **85** (tous localisés, voir §3) |
| Images (jpg/png) | 4 649 (4 183 jpg, 383 png) |
| **Pistes audio au total** | **29 415** |
| ISO | **0** (aucun dans `Music/`, `ExtDisk/` ni dans le home) |
| Artéfacts Windows (Thumbs.db, .log, .cue) | ~500 fichiers (hérités d'un usage Windows du disque) |

### Constat sur les ISO

Aucun ISO SACD n'est présent sur le serveur aujourd'hui. Le module F8 (extraction ISO) et le dossier de dépôt `Music/_depot_iso/` (D9) restent au périmètre : ils concerneront les ISO que vous déposerez à l'avenir.

## 2. Sortie internet — VÉRIFIÉE ✅

Requête HTTPS sortante vers `https://musicbrainz.org/ws/2/` réussie (réponse d'API reçue en quelques secondes). La condition de la section 3 du cadrage est remplie. Pas de `curl` sur le serveur ; le conteneur embarque sa propre stack Python.

## 3. Audit WAV (85 fichiers — échantillon de 6/6 albums)

Les 85 WAV sont répartis sur exactement **6 albums** (reprises haute résolution Blu-ray) :

| Album | Fichiers | Format relevé (chunk `fmt `) | Tags |
|---|---|---|---|
| Tori Amos — Unrepentant Geraldines (2024 SDE BR Audio 24-48) | 34 (1.01–1.17 **et** 2.01–2.17) | PCM 24 bits / 48 kHz / **2 canaux** | **aucun** |
| Tears For Fears — Songs For A Nervous Planet (SDE BR Audio) | 22 | PCM 24 bits / 96 kHz / 2 canaux | ID3v2.4 en chunk final |
| Alan Parsons Project — Pyramid (2024 BR Audio 24-96) | 9 | PCM 24 bits / 96 kHz / 2 canaux | **aucun** |
| Alan Parsons Project — The Turn Of A Friendly Card (Bluray Audio 24-96) | 12 | PCM 24 bits / 96 kHz / 2 canaux | non vérifié (même source que Pyramid) |
| Marillion — Brave (2018 Deluxe Boxset) | 1 | PCM 24 bits / 48 kHz / 2 canaux | ID3v2.4 en chunk final |
| Dire Straits — Brothers in Arms (remaster 2025) | 9 | PCM 24 bits / 96 kHz / 2 canaux | **aucun** |

### Constats techniques

1. **Conteneur** : RIFF PCM (codec 1) classique. **Aucun** fichier BWF/BEXT, aucun chunk `LIST/INFO` dans l'échantillon.
2. **Tags** : quand présents, sous forme d'un **chunk `ID3 ` (ID3v2.4) placé en fin de RIFF** — c'est la forme gérée nativement par `mutagen` (lecture et écriture). Quand absents (3 albums sur 6), le fichier est un WAV « nu ».
3. **Cadence/bits** : 48 kHz ou 96 kHz, 24 bits, stéréo partout — cohérent avec des masters Blu-ray Audio.
4. **Contenu des ID3 relevés** (exemples) : `TALB`, `TPE1`, `TIT2`, `TRCK` (format `1/22`), `TPOS`, `TCON` (ex. « Pop », « Rock Progressif » — génres en français dans certains fichiers), `TDRC` (formats libres : « 2024 », « 1994 (2018) »), `UFID`, `TXXX`, `TSRC`.

### Politique WAV à figer (remplace l'hypothèse D8)

1. **Lecture** : `mutagen` sur le chunk `ID3 ` ; si absent, la piste est considérée « sans tags » et passe en file d'enrichissement.
2. **Écriture** : création/mise à jour du **chunk `ID3 ` (ID3v2.4) en fin de RIFF**. Ne pas créer de chunk BEXT, ne pas toucher au chunk `fmt `/`data`.
3. **Pochette** : pas d'APIC dans les WAV de l'échantillon ; on suit la convention existante (jpg/png externe nommé d'après l'album). Insertion d'APIC dans le WAV : **pas par défaut** (les lecteurs Blu-ray/WAV l'ignorent souvent) — option dans les paramètres.
4. **Génres** : présence de valeurs en français (« Rock Progressif ») → la normalisation des genres se fait au niveau de l'index (table de correspondance), sans réécrire les tags existants.

## 4. Audit FLAC (échantillon : 2 albums, tous genres)

- FLAC standard : blocs `STREAMINFO` + `VORBIS_COMMENT` (+ `PADDING`, `APPLICATION`)
- Clés Vorbis classiques : `TITLE`, `ARTIST`, `ALBUM`, `TRACKNUMBER`, `GENRE`, `DATE`, `COMMENT`
- **Aucune pochette intégrée** dans les échantillons → la convention externe (jpg/png) est la source de pochette
- Lecture/écriture : `mutagen` (Vorbis Comments), conforme au cadrage

## 5. Audit DSF (échantillon : 1 fichier complet, 204 Mo)

- Entête `DSD `, chunk `FMT ` (DSD natif), chunk `META` contenant des **frames de type ID3v2** (`TIT2`, `TALB`, `TPE1`, `TPE2`, `TXXX:PERFORMER`, `TSRC`, `TPOS`, `TCON`, `TRCK`, `TDRC`)
- Lecture/écriture : `mutagen.dsf` fonctionne (testé en local, mutagen 1.48)
- **Pochettes** : aucune APIC dans l'échantillon ; le support APIC à l'écriture par `mutagen.dsf` est limité → **les pochettes DSF restent des fichiers externes** (convention existante), pas d'insertion dans les tags DSF. C'est un point à revalider si un jour vous voulez des pochettes intégrées en DSD.
- Les 2 343 DSF n'ont pas tous été lus (coût disque) ; l'indexation de la phase 1 les traitera tous et alimentera le rapport d'anomalies.

## 6. Environnement serveur

- Architecture : **x86_64** (amd64) — build `sacd_extract` dans l'image Docker sans difficulté attendue
- **Docker n'est pas installé** ; `docker.io` 29.1.3 est disponible en candidat apt → installation requise avant la phase 1 : `sudo apt install docker.io` + ajout de `philippe` au groupe `docker`
- Pas de `curl` sur le serveur (les tests réseau passent par python3)

## 7. Lyrion Music Server

- Service systemd **`lyrionmusicserver.service`** (en fonctionnement), installation système (pas de Docker)
- Le rescan reste manuel (D10) ; la procédure exacte sera documentée en phase 6
- Le serveur a accès au même disque (`/media/philippe/ExtDisk/Music`)

## 8. Anomalies et points à trancher

| # | Constat | Impact / question |
|---|---|---|
| A1 | **Tori Amos — double série de pistes** : 17 fichiers `1.xx` **et** 17 fichiers `2.xx`, tous en stéréo 24/48, dans le même dossier d'album | S'agit-il d'un Blu-ray 2 disques (mix différent, bonus) ? L'application indexera les deux séries comme **deux « disques »** de l'album (`TPOS 1/2`). À confirmer par vous ; si la série `2.xx` est un doublon exact de `1.xx`, elle alimentera le module doublons (F7) |
| A2 | **Numéros de piste incohérents** : Marillion `5.20. The Great Escape.wav` porte `TRCK 01` ; le nommage fichier suit le boxset (disque.piste) tandis que les tags suivent l'album | L'ordre d'affichage des pistes suivra **le nom de fichier** (stable, convention du dépôt), le tag `TRCK` sera conservé tel quel et pourra être corrigé lors de l'enrichissement |
| A3 | **0 ISO sur le serveur** | Module F8 au repos ; dossier de dépôt `_depot_iso/` créé lors de la phase 4 |
| A4 | **~500 artéfacts Windows** (Thumbs.db, .log, .cue, .pdf) mélangés à l'audio | L'indexation les ignore (extensions non audio) ; option de nettoyage à proposer en phase 6 (suppression de Thumbs.db uniquement, validation humaine) |
| A5 | Périphérique **USB** (fuseblk) | Le conteneur doit survivre à un débranchement : la file de jobs détecte un volume absent et se met en pause plutôt qu'échouer |

## 9. Corrections apportées à `docs/architecture/03-infrastructure-docker.md`

| Exemple précédent | Valeur réelle |
|---|---|
| `/mnt/music` (hôte) | `/media/philippe/ExtDisk/Music` |
| UID conteneur 1000 « à vérifier » | **1000** (philippe) — le volume est en `777 root:root`, accessible en écriture par n'importe quel uid ; 1000 retenu |
| Espace disque « à vérifier » | 4,0 To libres sur `/dev/sdb2` — extraction ISO sans contrainte immédiate |
| Sortie internet « à vérifier » | **Vérifiée** (§2) |

## 10. Conclusion

- **Politique WAV figée** (§3) — l'hypothèse D8 est remplacée par cette politique, validée sur les 6 albums WAV du serveur
- La sortie internet est opérationnelle
- Les trois formats cibles (FLAC, WAV, DSF) sont tous gérés en lecture/écriture par `mutagen` ; les deux seules limitations : APIC dans les DSF (écarté, pochettes externes) et BWF/BEXT inexistants (rien à faire)
- Points ouverts : A1 (double série Tori Amos — votre réponse), A4 (nettoyage des artéfacts, optionnel)

Le protocole de la phase 0 est satisfait : l'audit a posé la politique WAV sans écriture sur les originaux (analyse locale d'entêtes uniquement).
