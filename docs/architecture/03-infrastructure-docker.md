# 03 — Infrastructure Docker

Un seul conteneur. L'image est sur mesure : Python 3.12, `mutagen`, `sacd_extract`, et le reste de l'application. Les livrables de ce document sont `docker/Dockerfile` et `docker/docker-compose.yml` (commités avec ce document).

## 1. Conteneur

| Aspect | Choix | Justification |
|---|---|---|
| Base | `python:3.12-slim` | Surface réduite, pip natif |
| Binaire externe | `sacd_extract` (compilé dans l'image, outil de référence pour SACD ISO) | F8 |
| Écoute | `8080:8080` (interface LAN du serveur) + authentification par mot de passe | Pas d'accès public (cadrage §2) : le serveur n'a que son IP privée ; l'app est protégée par `MLM_PASSWORD` (session signée 7 jours, cookie HttpOnly). Tunnel SSH reste possible en parallèle. Changement documenté dans docs/rapports/lan-access.md |
| User | `appuser` (uid 1000) | Volume réel : `/media/philippe/ExtDisk/Music` en `root:root` mode 777 — accessible en écriture par n'importe quel uid (vérifié phase 0) ; uid 1000 (philippe) retenu |
| Redémarrage | `restart: unless-stopped` | Disponibilité (cadrage §10) |
| Temps | UTC | Tous les horodatages de base/journaux en UTC |

## 2. Volumes

| Montage | Hôte (exemple) | Conteneur | Rôle |
|---|---|---|---|
| musique | `/media/philippe/ExtDisk/Music` (relevé phase 0, disque USB `/dev/sdb2`) | `/music` | Lecture/écriture de la bibliothèque (RW) |
| données | `/home/philippe/mlm/data` (réel — `/opt` nécessite root, chemin d'exemple remplacé) | `/data` | Base SQLite, sauvegardes, fichiers de travail (log jobs, cache) |

Règle : **le conteneur ne touche à rien d'autre**. Aucun autre volume, aucun socket.

## 3. Variables d'environnement

| Variable | Défaut | Rôle |
|---|---|---|
| `MLM_MUSIC_ROOT` | `/music` | Racine de la bibliothèque (chemin conteneur) |
| `MLM_DATA_DIR` | `/data` | Base SQLite + sauvegardes |
| `MLM_DB_PATH` | `/data/mlm.db` | Chemin de la base |
| `MLM_USER_AGENT` | `Music-Library-Manager/1.0 (usage non commercial; contact local)` | En-tête obligatoire des requêtes MusicBrainz (cadrage F9.7) |
| `MLM_SCAN_INTERVAL_MIN` | `30` | Fréquence du scan incrémental (F6) |
| `MLM_BACKUP_RETENTION_DAYS` | `7` | Rétention des sauvegardes SQLite |

Tout le reste (conserver_iso, chemins quarantaine/dépôt, etc.) vit dans la table `params` de la base, pas dans l'environnement : modifiable à chaud via l'UI, sauvegardé avec la base.

## 4. Dockerfile (extrait)

```dockerfile
FROM python:3.12-slim
# dépendances système : sacd_extract (compilé) + ffmpeg (mesure LRA / décodage DSD) + utilitaires
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libssl-dev pkg-config git ca-certificates sqlite3 ffmpeg \
    && git clone --depth 1 https://github.com/urosz/sacd_extract.git /tmp/sacd \
    && make -C /tmp/sacd && cp /tmp/sacd/sacd_extract /usr/local/bin/ \
    && rm -rf /tmp/sacd /var/lib/apt/lists/*
# application
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY src/ /app/src/
RUN useradd -u 1000 -m appuser && mkdir -p /data /music && chown appuser /data /music
USER appuser
WORKDIR /app
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/admin/sante', timeout=5)"
CMD ["python", "-m", "mlm"]
```

Points d'attention :
- `sacd_extract` est compilé **dans** l'image (pas de dépendance hôte) ; le serveur est **x86_64** (relevé phase 0) — le build sera validé au premier `docker compose build` de la phase 1, fallback : binaire précompilé amd64
- Le `HEALTHCHECK` pointe sur l'endpoint santé (doc 02 §9) : Docker redémarre le conteneur s'il ne répond plus
- Le conteneur **redémarre les jobs interrompus** au boot (relance des jobs `en_cours`/`suspendue`, doc 01 §iso_jobs) — c'est la garantie de reprise après crash

## 5. Compose

Voir `docker/docker-compose.yml`. Résumé :

- service unique `mlm`, image construite depuis `docker/Dockerfile`
- `ports: ["8080:8080"]` — interface LAN du serveur uniquement (pas d'accès public : le serveur n'a que son IP privée)
- `env_file: .env` (local, non versionné) : contient `MLM_PASSWORD` — sans cette variable, l'authentification est désactivée et l'accès se limite à la boucle locale du serveur
- volumes : `/media/philippe/ExtDisk/Music:/music`, `/home/philippe/mlm/data:/data`
- `restart: unless-stopped`
- pas de dépendance d'autres services (SQLite embarqué, pas de base externe)

## 6. Accès utilisateur

Mode principal : réseau privé (LAN), depuis n'importe quel poste du réseau :

```
http://192.168.0.190:8080
```

- Mot de passe demandé à l'ouverture (session 7 jours, cookie `mlm_session` HttpOnly ; bouton « Déconnexion » dans le menu)
- L'application n'est joignable que via l'IP privée du serveur — aucune exposition publique (pas de routage, pas de DNS, pas de port vers l'extérieur)
- Le mot de passe vit dans `/home/philippe/mlm/.env` (non versionné) : `MLM_PASSWORD=...` ; pour le changer : éditer le fichier puis `docker compose up -d`
- Les tokens de session sont signés (HMAC dérivé du mot de passe par PBKDF2) : pas de session stockée, un changement de mot de passe invalide automatiquement toutes les sessions
- `/api/admin/sante` reste ouvert sans session (utilisé par le healthcheck Docker) : il ne renvoie que des compteurs, aucune donnée de catalogue

Mode alternatif : tunnel SSH (identique, passe par le mot de passe de l'app si `MLM_PASSWORD` est défini) :

```bash
ssh -L 8080:127.0.0.1:8080 philippe@192.168.0.190
# puis ouvrir http://127.0.0.1:8080
```

## 7. Sauvegarde et exploitation

- **Sauvegarde SQLite** : job applicatif quotidien (au premier boot de la journée) : `sqlite3 .backup` vers `/data/backups/mlm-AAAA-MM-JJ.db`, purge au-delà de `MLM_BACKUP_RETENTION_DAYS`. Le conteneur étant l'unique écrivain de la base, le backup online est sûr (WAL)
- **Sauvegarde de l'arborescence de travail** : `/data` (base + journaux + backups) est petit (< 100 Mo estimé) — la doc utilisateur (phase 6) indiquera de l'inclure dans la sauvegarde du serveur ; les fichiers audio ne sont pas sauvegardés par l'application (responsabilité de l'hôte)
- **Mises à jour** : rebuild de l'image (`docker compose build` + `up -d`) ; les migrations de base s'appliquent au boot (doc 01 §6)
- **Logs** : journalisation structurée (JSON) sur stdout → journal de Docker ; les logs de jobs (sacd_extract) sont aussi persistés dans `/data/jobs/<id>.log`
- **Sortie internet** : vérifiée phase 0 (HTTPS sortant vers musicbrainz.org opérationnel depuis le serveur)
- **Prérequis relevé phase 0** : **Docker n'est pas installé** sur le serveur — installation à faire avant la phase 1 : `sudo apt install docker.io` (candidat 29.1.3) + ajout de `philippe` au groupe `docker`
- **Volume USB** : le disque est un périphérique USB (fuseblk) ; si le disque est débranché, la file de jobs se met en pause (détection du volume absent) et le conteneur reste en attente plutôt qu'en échec répété
