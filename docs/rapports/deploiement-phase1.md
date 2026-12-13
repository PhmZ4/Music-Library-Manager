# Rapport — Phase 1 : déploiement conteneur + MVP catalogue (lecture seule)

Date : 13 décembre 2026
Statut : **MVP en service** sur le serveur (conteneur `mlm`, port 127.0.0.1:8080)

## 1. Ce qui est en production

| Élément | Valeur |
|---|---|
| Image Docker | `mlm:latest` (1,52 Go) — Python 3.12-slim, `mutagen`, `ffmpeg`, `sacd_extract` (compilé CMake) |
| Conteneur | `mlm`, `restart: unless-stopped`, `cap_drop: ALL`, `no-new-privileges` |
| Écoute | `127.0.0.1:8080` uniquement (pas d'accès public) |
| Accès | `ssh -L 8080:127.0.0.1:8080 philippe@192.168.0.190` puis `http://127.0.0.1:8080` |
| Base | `/home/philippe/mlm/data/mlm.db` (28 083 pistes, 2 398 albums, 304 litiges) |
| Musique | `/media/philippe/ExtDisk/Music` monté en `/music` (lecture + écriture tags à venir) |

## 2. Fonctionnalités en ligne (phase 1 + 2 fusionnées, lecture seule)

- Tableau de bord : pistes, albums, artistes, pochettes, genres, répartition par format et statut, litiges ouverts
- Arborescence Artistes → Albums → Pistes (1 038 artistes)
- Recherche plein texte (titre/artiste/album) + filtres genre, année, format
- Vue des litiges (lecture seule — la résolution interactive arrive avec la phase 6)
- Affichage des pochettes (2 389), service `/pochettes/{id}` confiné au volume musique
- `GET /api/admin/sante` (healthcheck Docker)

## 3. Décisions techniques prises pendant le déploiement

| # | Décision | Motif |
|---|---|---|
| P1-1 | Repo `sacd_extract` = `Sound-Linux-More/sacd-extract` (build CMake) | L'URL initiale `urosz/sacd_extract` n'existe pas (clone 404/credential) |
| P1-2 | `libxml2-dev` ajouté à l'image | Dépendance CMake de sacd_extract |
| P1-3 | `PYTHONPATH=/app/src` dans l'image | Le package est dans `/app/src/mlm/`, `python -m mlm` ne le trouvait pas |
| P1-4 | `MLM_MUSIC_HOST_PREFIX` | La base stocke les chemins hôte (`/media/philippe/ExtDisk/Music/...`) ; le conteneur traduit vers `/music`. La base reflète le système de fichiers réel (lisible par un humain), le conteneur est un détail d'implémentation |
| P1-5 | **Aucune évaluation booléenne implicite sur les colonnes texte en SQL** | Anomalie détectée : ce build SQLite (3.46.1 / Python 3.13) évalue tout texte non vide comme **falsy** dans un `WHERE <colonne>` implicite (`SELECT 1 WHERE 'Folk'` → 0 ligne, alors que la sémantique documentée donne 1). Toutes les requêtes de l'app utilisent désormais des comparaisons explicites (`IS NOT NULL AND != ''`). Règle à appliquer au code des phases suivantes |
| P1-6 | Déploiement `docker run` (équivalent du compose) | Le plugin `docker-compose-v2` n'est pas installé sur le serveur (exige sudo) — à installer pour la mise en forme production |

## 4. Anomalie SQLite documentée (P1-5) — à surveiller

Reproduit de façon isolée (base mémoire, sans aucune donnée du projet) :

```
SELECT 1 WHERE 'Folk'   -> 0 ligne   (attendu : 1)
SELECT 1 WHERE 1        -> 1 ligne   (correct)
SELECT 1 WHERE 'x' > '' -> 1 ligne   (correct)
```

L'impact réel est resté limité (deux requêtes de genre, corrigées). Le conteneur de production utilise Python 3.12-slim (autre build SQLite) : le comportement peut y être normal, mais l'écriture explicite est imposée par prudence.

## 5. À faire / en attente

| # | Action | Qui |
|---|---|---|
| 1 | Installer `docker-compose-v2` (`sudo apt-get install -y docker-compose-v2`) puis basculer sur `docker compose up -d` (fichier déjà dans le repo, `docker/`) | Utilisateur (sudo requis) |
| 2 | Purger l'ancienne base `/home/philippe/mlm/library.db` (remplacée, identifiée) | Utilisateur — le garde-fou de la session Hermes bloque les suppressions |
| 3 | Basculer le conteneur utilisateur en `appuser` (uid 1000) si des écritures de tags apparaissent en 2026+ : les fichiers du volume sont possédés par philippe (uid 1000) — cohérent | À vérifier en phase 3 |
| 4 | Changer le mot de passe du Macmini (partagé en clair dans la conversation) | Utilisateur |
| 5 | Phase 3 : édition des métadonnées + pochettes + journal des écritures | Hermes |

## 6. Accès utilisateur (rapide)

```bash
# sur votre machine habituelle :
ssh -L 8080:127.0.0.1:8080 philippe@192.168.0.190
# puis ouvrir : http://127.0.0.1:8080
```

Le tunnel peut rester ouvert en permanence ; l'application n'écoute que sur la boucle locale du serveur.
