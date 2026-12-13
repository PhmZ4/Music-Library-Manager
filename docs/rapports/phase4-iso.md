# Phase 4 — Module ISO (F8) : rapport de déploiement

Date : 2026-12-13 · Branche : `hermes/module-iso` · Image : `mlm:latest` (v0.3)

## 1. Périmètre livré

Extraction des ISO SACD en DSF, conformément au cadrage §8 et aux décisions D4/D5/D9/D11 :

| Règle | Implémentation |
|---|---|
| Espace disque vérifié **avant** extraction | Refus si estimation (taille ISO × 2,5) > espace libre du volume musique |
| Reconnaissance de l'image | `sacd_extract -P` (info disque/TOC) avant toute écriture ; image non reconnue → job en échec, rien n'est écrit |
| Destination | `Music/_a_classer/<nom de l'ISO>/` (quarantaine D5) ; dossiers `_a_classer` et `_depot_iso` créés automatiquement (D9) |
| Reprise après interruption | Relance possible : `sacd_extract` réécrit les fichiers au même nom, pas de doublon |
| Vérification d'intégrité | En-têtes DSF lisibles (mutagen, durée > 0) + nombre de pistes vs TOC |
| **Doute → validation humaine** (D4) | Statut `validation_humaine` + litige `doute_iso` + ISO conservé ; deux actions : « Valider, supprimer l'ISO » ou « Conserver l'ISO » |
| Suppression de l'ISO (D4) | Uniquement après vérification réussie ; paramètre global « conserver les ISO » (`settings.keep_iso`) |
| Indexation des extraits | Indexation incrémentale de l'arbre : statut **quarantaine**, idempotente, alimente la file d'enrichissement (phase 5) |
| Rescan LMS | Bannière de rappel sur la page ISO + accusé de rescan (`settings.rescan_ack`) |
| File de jobs | Un job ISO à la fois ; file séquentielle, logs dans `/data/iso.log` |

## 2. Livrables

- `src/mlm/iso.py` (341 lignes) : orchestration (démarrage, thread de job, vérification, suppression conditionnelle, validation humaine, rescan)
- `src/mlm/indexation.py` (185 lignes) : indexation incrémentale d'un sous-arbre (réutilise la logique de lecture de `mlm_index.py`, chemins stockés au préfixe hôte comme la base)
- `src/mlm/app.py` : 5 endpoints — `GET /iso` (page), `POST /iso/demarrer`, `POST /iso/jobs/{id}/valider`, `POST /iso/param`, `GET /api/iso/etats`
- `src/mlm/templates/iso.html` + navigation + styles des statuts de jobs
- `src/mlm/db.py` : table `settings` (création paresseuse idempotente), `data_dir()`

## 3. Tests (conteneur de test isolé, volume de test, zéro écriture sur la bibliothèque réelle)

| # | Test | Résultat |
|---|---|---|
| 1 | Refus d'espace : ISO creux 2 To (estimation 5,5 To > 95 Go libres) | ✅ refus propre avec les deux valeurs |
| 2 | ISO factice (1 Mo de bruit) → non reconnu comme SACD | ✅ job en échec, message clair, aucune écriture |
| 3 | Indexation incrémentale d'un album réel (3 FLAC copiés) en quarantaine | ✅ 1 album / 3 pistes, statut quarantaine, chemins préfixe hôte |
| 3b | Idempotence (2e passe sur le même arbre) | ✅ toujours 1 album / 3 pistes |
| 4 | `verifier_integrite` : cas ok (2=2), doute (2≠3), échec (0) | ✅ les 3 chemins |
| 5 | Cycle complet de validation humaine : job en doute → « Conserver l'ISO » → litige fermé, ISO conservé sur disque, re-validation refusée | ✅ |
| 5b | Détail de validation consigné dans le job (coalesce) | ✅ |
| 6 | Page `/iso` et API `/api/iso/etats` | ✅ rendu et JSON valides |

**Limite assumée** : le test de bout en bout d'extraction (ISO SACD réel → DSF) n'a pas pu être réalisé — **0 ISO dans la bibliothèque actuelle** (audit phase 0). Le pipeline complet (reconnaissance → extraction → vérification → indexation → suppression) sera exercé sur votre premier dépôt réel dans `Music/_depot_iso/`. Toute anomalie éventuelle sur un vrai TOC sera visible dans le statut du job et le log `/data/iso.log`.

## 4. Anomalies corrigées pendant les tests

1. Deux appels `c.execute(sql, params, job_id)` — 3 arguments au lieu de 2 (job_id hors du tuple) → job en échec « erreur inattendue »
2. `Path(...).rstrip("/")` — méthode inexistante sur PosixPath
3. Chemins stockés avec le préfixe **conteneur** (`/music/...`) au lieu du préfixe **hôte** → cassait l'idempotence et la cohérence de la base ; ajout de la conversion `_to_host`
4. `dossier` de l'album stocké comme le chemin du **premier fichier** au lieu du **dossier** (cause du `UNIQUE constraint` en 2e passe)
5. Format du litige `doute_iso` incohérent entre création (`"ISO nom : "`) et fermeture (`LIKE 'ISO nom:%'`) → le litige ne serait jamais fermé automatiquement
6. `detail` NULL : la mention « validation humaine » était perdue (`NULL || texte = NULL` en SQLite) → `coalesce`

## 5. Déploiement production

- Sauvegarde de la base avant recréation du conteneur
- Dossiers `Music/_depot_iso/` et `Music/_a_classer/` créés dans l'arbre réel (convention D9)
- Conteneur `mlm` re-créé avec l'image v0.3, écoute `127.0.0.1:8080`

## 6. Usage

```
Déposer vos ISO dans :  /media/philippe/ExtDisk/Music/_depot_iso/
Page ISO (menu) :        bouton « Extraire » par ISO, ou formulaire de chemin
Après job terminé :      rescan manuel de Lyrion Music Server (bannière de rappel)
```

Les extraits apparaissent au catalogue avec statut « quarantaine » (indicateur permanent) et sont les premiers candidats de l'enrichissement MusicBrainz (phase 5), dont la validation autorisera leur déplacement dans l'arbre `Genre/Artiste/Album`.
