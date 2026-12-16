# 03 — Infrastructure Docker — état réel

Un seul conteneur. Image sur mesure : Python 3.12, `mutagen`, `sacd_extract`,
`ffmpeg`. Livrables : `docker/Dockerfile` + `docker/docker-compose.yml`
(commités) + `requirements.txt` (versions épinglées — vague 2, P2.7).

## 1. Serveur (relevé phase 0)

| Aspect | Valeur |
|---|---|
| OS | Ubuntu 24.04 LTS, x86_64 (192.168.0.190) |
| Docker | docker.io 29.1.3 + docker-compose-v2 2.40.3 (installés en production) |
| Bibliothèque | `/media/philippe/ExtDisk/Music` — disque **USB** `/dev/sdb2` (5,5 To) |
| Données | `/home/philippe/mlm/data` (`/opt` nécessitant root, chemin d'exemple remplacé) |
| Sortie internet | HTTPS sortant vers musicbrainz.org vérifié (phase 0) |

## 2. Conteneur

| Aspect | Choix | Justification |
|---|---|---|
| Base | `python:3.12-slim` | Surface réduite |
| `sacd_extract` | **compilé dans l'image** (CMake + `libxml2-dev`), commit épinglé `39c4c12` | F8, image reproductible (vague 2) |
| `ffmpeg` | paquet Ubuntu 6.1.1 dans l'image | Mesure LRA (ebur128) + décodage DSD→PCM |
| Écoute | `8080:8080` (LAN) + mot de passe | Pas d'accès public ; sans `MLM_PASSWORD` → écoute 127.0.0.1 uniquement (vague 2, P2.1) |
| User | `appuser` (uid 1000) | Volume musique en 777 — accessible par n'importe quel uid |
| Confinement | `cap_drop: [ALL]`, `no-new-privileges` | |
| Redémarrage | `unless-stopped` | |
| Healthcheck | `GET /health` (60 s, 3 essais) | `/health` ouvert sans session, sans donnée |

## 3. Volumes

| Montage | Hôte | Conteneur | Rôle |
|---|---|---|---|
| musique | `/media/philippe/ExtDisk/Music` | `/music` | Bibliothèque (RW) |
| données | `/home/philippe/mlm/data` | `/data` | Base SQLite, sauvegardes, logs |

Le conteneur ne touche à rien d'autre. Les chemins stockés en base utilisent le
préfixe hôte ; la traduction hôte↔conteneur est centralisée dans
`db.container_path()` (`MLM_MUSIC_HOST_PREFIX`).

## 4. Variables d'environnement (réelles)

| Variable | Défaut | Rôle |
|---|---|---|
| `MLM_PASSWORD` | — (dans `.env`) | Mot de passe d'accès — absent = auth désactivée + écoute 127.0.0.1 seulement |
| `MLM_MUSIC_ROOT` | `/music` | Racine bibliothèque (côté conteneur) |
| `MLM_MUSIC_HOST_PREFIX` | `/media/philippe/ExtDisk/Music` | Préfixe des chemins stockés en base |
| `MLM_DATA_DIR` | `/data` | Base + sauvegardes + logs |
| `MLM_DB_PATH` | `/data/mlm.db` | Chemin de la base |
| `MLM_PORT` | `8080` | Port d'écoute interne |

`.env` local (`/home/philippe/mlm/.env`, non versionné, chmod 600) : contient
`MLM_PASSWORD` — le seul secret du système.

*Nettoyé (vague 3) : les variables mortes `MLM_USER_AGENT` (le code utilise un
agent codé en dur), `MLM_SCAN_INTERVAL_MIN` (pas de scan automatique) et
`MLM_BACKUP_RETENTION_DAYS` (rétention dans `backup.sh`) étaient dans le compose
sans être lues.*

## 5. Démarrage et reprise

- `python -m mlm` → `logs.setup()` → **récupération des jobs interrompus**
  (vague 1, P1.2 : les jobs `en_cours` d'un processus précédent sont passés en
  `echec` — sans ça ils bloqueraient les re-lancements pour toujours) →
  uvicorn
- Migrations paresseuses (doc 01 §6) au premier accès à la base
- Dossiers de convention créés au premier besoin : `Music/_depot_iso/`,
  `Music/_a_classer/`, `Music/_corbeille/`

## 6. Logs (régime unique — vague 3)

- Module `src/mlm/logs.py` : logger `mlm` (+ enfants par domaine : `mlm.iso`,
  `mlm.doublons`, `mlm.auth`, `mlm.edition`, `mlm.enrich`, `mlm.caa`,
  `mlm.quarantaine`, `mlm.corbeille`, `mlm.job`, `mlm.main`)
- Format : `AAAA-MM-JJTHH:MM:SSZ | NIVEAU | module | message` (UTC systématique)
- Sorties : **stdout** (`docker logs mlm`) + **`/data/mlm.log`** avec rotation
  (10 Mo × 5). Les anciens `iso.log`/`doublons.log` (texte brut) ne sont plus
  alimentés
- Événements logués au minimum : login succès/échec/verrouillage (avec IP),
  **échecs d'écriture de tags** (fichier + erreur), démarrage/fin/erreur de
  chaque job (hash, mesure, ISO), **tout déplacement disque** (corbeille, purge,
  sortie de quarantaine, suppression ISO), téléchargements de pochettes CAA
- `tag_writes` (D7) reste la source de vérité des écritures — les logs ne la
  dupliquent pas

## 7. Accès utilisateur

- **LAN** : `http://192.168.0.190:8080` + mot de passe (session 7 jours,
  cookie `mlm_session` HttpOnly ; bouton « Déconnexion »)
- **Tunnel SSH** (en parallèle) : `ssh -L 8080:127.0.0.1:8080 philippe@192.168.0.190`
- Changer le mot de passe : éditer `/home/philippe/mlm/.env` puis
  `docker compose up -d` (dans `/home/philippe/mlm/`)
- Sessions signées (HMAC dérivé du mot de passe par PBKDF2, **calcul mis en
  cache** — vague 2, P3.2) : pas de session stockée, changer le mot de passe
  invalide toutes les sessions

## 8. Sauvegarde et exploitation

- **Sauvegarde mensuelle** (décision du commanditaire) : cron
  `0 4 1 * * /home/philippe/mlm/bin/backup.sh` — `sqlite3 .backup` (sûr sur
  base WAL), vérification `integrity_check` + comptage des pistes, rétention 12
  (≈ 12 mois), log `/home/philippe/mlm/backups/backup.log`
- **Restauration** : `cp` de la sauvegarde sur `mlm.db`, `docker compose restart`
  (procédure pas à pas dans `scripts/backup.sh` et le rapport d'exploitation)
- **Mises à jour** : `docker compose build` + `docker compose up -d` — les
  migrations s'appliquent au premier accès ; **recréer le conteneur** (pas
  `restart`) pour qu'il prenne l'image neuve
- **Sortie internet** : HTTPS sortant vérifié (musicbrainz.org)
- **Disque USB** : la bibliothèque est sur un périphérique USB — en cas de
  débranchement, les jobs échouent proprement (erreur journalisée), l'application
  reste serviable sur le catalogue ; rescan au remontage

## 9. Incidents opérationnels connus (journal de bord)

- **overlayfs / noyau (déc. 2026)** : le fichier `doubillons.py` de l'image
  devenait intermittemment illisible depuis le conteneur (ENOENT, l'app
  fonctionnant par cache mémoire) ; source et couche d'image saines (vérifié par
  `docker save` + hash). Résolu par `sudo systemctl restart docker` (remontage).
  Si récidive : même commande, et vérifier `dmesg` + `smartctl`
- **Disk system** (sda) : SMART sain (0 secteur réalloué, relevé déc. 2026)
- **Disque USB** (sdb) : `dmesg` signale au boot « Preferred minimum I/O size
  512 bytes not a multiple of physical block size (4096 bytes) » — comportement
  connu des disques USB, sans impact observé sur les données
- **Garde-fou de session** : les suppressions définitives et les secrets sont
  gérés par l'humain (commandes fournies au fur et à mesure)
