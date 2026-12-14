# Accès LAN avec authentification — rapport de déploiement

**Date** : 2026-12-14 · **Version app** : 0.7.0 · **Branche** : `hermes/lan-access`

## 1. Contexte et correction de traçabilité

Le cadrage v6 imposait « pas d'accès public » et l'accès se faisait par tunnel SSH.
À l'usage, le tunnel au quotidien pesait : il a donc été décidé (demande du
commanditaire, 2026-12-14) d'exposer l'application sur le **réseau privé du
serveur** (LAN), protégée par **mot de passe unique**, sans aucun accès public.

Note de traçabilité : un message précédent du suivi de projet avait décrit ce
changement comme « déjà déployé » (URL, mot de passe, tests LAN). Un contrôle
de l'état réel du serveur et du dépôt a montré que **rien n'avait été codé ni
déployé** (image de phase 6, port 127.0.0.1, pas de `/login`, pas de `.env`).
Ce rapport documente la réalisation **effectivement exécutée et vérifiée** à la
date indiquée plus haut.

## 2. Conception

| Aspect | Choix | Justification |
|---|---|---|
| Exposition | `8080:8080` dans le compose | Le serveur n'a que son IP privée (192.168.0.190) : joignable du LAN seulement, pas d'accès public. Cadrage §2 « pas d'accès public » conservé |
| Authentification | Mot de passe unique, variable `MLM_PASSWORD` (`.env` local non versionné) | Monousers (cadrage) ; un seul compte, pas de base d'utilisateurs |
| Session | Token signé sans état : `<expiration_hex>.<HMAC-SHA256(secret, expiration_hex)>`, secret = PBKDF2(mot de passe), cookie `mlm_session` HttpOnly + SameSite=Lax, 7 jours | Aucune donnée de session stockée ; un changement de mot de passe invalide toutes les sessions d'un coup ; survivant aux redémarrages du conteneur |
| Chemins ouverts sans session | `/login`, `/static/*`, `/api/admin/sante` | Page de connexion + style ; le healthcheck Docker (`/api/admin/sante`) reste fonctionnel — il ne renvoie que des compteurs |
| Comportement sans `MLM_PASSWORD` | Authentification désactivée, écoute boucle locale (config historique) | Réversibilité : retirer la variable restaure l'état phase 6 |
| API non authentifiée | `401 JSON` (les pages : redirection vers `/login?next=...`) | Cohérence REST |

Fichiers : `src/mlm/auth.py` (module de session), `src/mlm/app.py` (middleware +
routes login/logout), `src/mlm/templates/login.html`, `docker/docker-compose.yml`
(port + `env_file`), `.gitignore` (`.env`), docs à jour (cadrage §2/§10, doc 03 §6).

**Bug latent corrigé au passage** : `src/mlm/static/style.css` existait mais
n'était jamais servi (pas de monteur `StaticFiles`) — les pages de production
étaient rendues **sans style** depuis la phase 1 (`GET /static/style.css` → 404
constaté sur la production avant changement). Montage ajouté ; vérifié 200.

## 3. Déploiement sur le serveur

1. Image `mlm:latest` reconstruite (code 0.7.0)
2. `/home/philippe/mlm/.env` créé (non versionné) : `MLM_PASSWORD=<12 caractères aléatoires>`, permissions 600
3. Sauvegarde de la base avant bascule : `/home/philippe/mlm/data/backup-20261214-lan.db` (intégrité ok, 28 083 pistes)
4. Bascule via `docker compose up -d` (compose du serveur synchronisé au repo)

## 4. Tests exécutés

Conteneur d'essai (port 8090, **copie de la base de production** 28 083 pistes,
volume musique en lecture seule, mot de passe d'essai) :

| # | Test | Résultat |
|---|---|---|
| 1 | `GET /` sans cookie → 302 `/login?next=/` | ✅ |
| 2 | `GET /login` → 200 (formulaire) | ✅ |
| 3 | `POST /login` mauvais mot de passe → 401, pas de cookie | ✅ |
| 4 | `POST /login` bon mot de passe → 302 `/` + `Set-Cookie: mlm_session; Path=/; HttpOnly` | ✅ |
| 5 | `GET /` avec cookie → 200, tableau de bord affiche les 28 083 pistes réelles | ✅ |
| 6 | `/api/admin/sante` et `/static/style.css` sans cookie → 200 / 200 | ✅ |
| 7 | `POST /logout` → 302 `/login` + cookie `Max-Age=0` | ✅ |
| 8 | Token falsifié / malformé → 302 `/login` (pas d'erreur 500) | ✅ |
| 9 | `GET /api/enrichissement/etats` sans cookie → 401 JSON | ✅ |
| 10 | Sans `MLM_PASSWORD` : aucune redirection d'auth (comportement historique) | ✅ |
| 11 | **Accès LAN réel** : `http://192.168.0.190:8080/` depuis un poste hors du serveur | en attente (bascule production) |

**Anomalie corrigée pendant les tests** : le `POST /login` renvoyait 401 avec
le bon mot de passe — dans FastAPI, les annotations simples (`mot_de_passe:
str = ""`) sont interprétées comme paramètres de query, pas champs de
formulaire ; corrigé avec `Form(...)` (les routes de la phase 3 utilisaient
déjà ce pattern).

**Limite documentée (design sans état)** : le logout efface le cookie côté
client, mais le token reste valide jusqu'à son expiration (7 jours max) —
c'est inhérent aux sessions signées sans état (comme les JWT). Le changement
de mot de passe invalide immédiatement toutes les sessions, c'est le reset
complet disponible.

Reste à valider en production (après création du `.env` par le commanditaire) :
bascule `docker compose up -d`, healthcheck, login et accessibilité LAN depuis
un poste hors du serveur.

## 5. Exploitation

- **Changer le mot de passe** : `nano /home/philippe/mlm/.env` puis
  `docker compose up -d` (dans `/home/philippe/mlm/`) — les sessions existantes
  sont immédiatement invalidées
- **Revenir au mode tunnel uniquement** : retirer `MLM_PASSWORD` du `.env`,
  passer le compose en `127.0.0.1:8080:8080`, `docker compose up -d`
- **Mot de passe du mot de passe** : le `.env` est en 600 `philippe` sur le
  serveur ; il n'existe dans aucun dépôt ni aucune sauvegarde de la base

## 6. Résidus / limites

- La page de login n'est pas servie si le conteneur ne démarre pas — identique
  au reste de l'app, sans plus
- Pas de verrouillage après N échecs (monousers, LAN de confiance) ; si
  souhaité plus tard, c'est une table compteur de quelques lignes
- Le healthcheck ouvert expose des compteurs (pistes/albums/litiges) sans
  authentification, sur le LAN uniquement : jugé acceptable pour un poste
  unique
