# 02 — API et frontend — état réel

Une seule application FastAPI (`src/mlm/app.py`) servant les **pages HTML**
(Jinja2, templates dans `src/mlm/templates/`) et quelques **endpoints JSON**
pour les actions sans rechargement. Pas de SPA, pas de framework HTMX, pas de
build frontend — un peu de JavaScript vanilla (auto-actualisation des jobs,
navigation A-Z).

## 1. Conventions

- **Authentification** (vague 2) : middleware — si `MLM_PASSWORD` est défini,
  toute route sauf `/login`, `/static/*`, `/health` exige une session (cookie
  `mlm_session`, signé, 7 jours, HttpOnly). Sans session : 302 → `/login`
  (pages) ou 401 (routes `/api/`). Anti brute-force : 10 échecs par IP →
  verrouillage 10 min (429).
- **Formulaires** : POST → **303 + `?msg=...`** (message affiché en page,
  bandeau vert/rouge) — jamais de JSON renvoyé à un navigateur (vague 1, P0.4)
- **Routes JSON** (`/api/*`) : réponses compactes `{"ok":..., "erreur":...}`
  ou listes ; utilisées par les boutons « sans rechargement » (jobs, états)
- **Codes** : 404 (entité introuvable), 401 (non authentifié), 409 (conflit :
  litige ouvert avant purge corbeille, job déjà actif), 429 (login verrouillé)
- **Dates** : UTC, format `AAAA-MM-JJ HH:MM:SS`
- **Bannière rescan LMS** (D10) : affichée sur les pages principales quand une
  modification (extraction ISO, enrichissement validé) n'a pas encore été
  accusée ; l'accusé est un réglage `settings.rescan_ack`
- Compteurs permanents dans la navigation : litiges ouverts, albums en quarantaine

## 2. Authentification et administration

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/login` | Formulaire de mot de passe |
| POST | `/login` | 302 + cookie si bon ; 401 sinon ; 429 si verrouillé |
| POST | `/logout` | Efface le cookie |
| GET | `/health` | `{"ok":true}` — **ouvert sans session** (healthcheck Docker) |
| GET | `/api/admin/sante` | Compteurs (albums/pistes/litiges) + intégrité — protégé par session (vague 2, P2.6) |

## 3. Catalogue et navigation (F2)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/` | Tableau de bord : compteurs globaux (par format, statut), bannières, lien litiges |
| GET | `/artistes` | Index des artistes avec navigation A-Z (vague 1, P0.5) |
| GET | `/artistes/{id}` | Fiche artiste : ses albums (n_albums calculé dans la requête) |
| GET | `/albums/{id}` | Fiche album : pistes triées, pochette, statut, boutons Éditer / Enrichir |
| GET | `/pochettes/{id}` | Service de l'image (réel chemin, `realpath` confiné à la bibliothèque — vague 2, P2.4) |
| GET | `/recherche` | Plein texte + filtres (genre, format, statut) — LIKE paramétré, doc 01 §4 |

## 4. Édition des métadonnées (F4) et journal (D7)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/albums/{id}/editer` | Formulaire album (4 champs + case « appliquer aux pistes ») + un formulaire par piste (6 champs) |
| POST | `/albums/{id}/editer` | Écriture des tags (toutes les pistes si case cochée) + base + journal ; **rollback de la base si un fichier échoue** (vague 1, P1.5) |
| POST | `/pistes/{id}/editer` | Écriture d'une piste |
| POST | `/albums/{id}/pochette` | Upload de pochette : plafond 30 Mo, anti-bomb Pillow (40 Mpx), normalisation JPEG ≤ 1000 px, nommée d'après l'album (D3) ; case optionnelle d'intégration dans les tags (FLAC/DSF) |
| GET | `/journal` | Vue du journal D7 (filtres source/type/texte) |
| POST | `/journal/annuler/{id}` | Réécrit l'ancienne valeur (fichier + base) et journalise l'annulation |

Règle d'écriture : **champ vide du formulaire = tag conservé tel quel** —
l'effacement ne passe que par l'annulation journalisée. Les échecs d'écriture
sont logués (fichier + erreur, doc 03 §6) et affichés en page.

## 5. Module ISO (F8)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/iso` | Vue ISO : ISO détectés (statut, taille), jobs, paramètre « Conserver les ISO », bannière rescan |
| POST | `/iso/demarrer` | Démarre l'extraction : chemin confiné à la bibliothèque (vague 2, P2.4), vérification d'espace (ISO × 2,5), refus si un job ISO est actif (409) |
| POST | `/iso/jobs/{id}/valider` | Validation humaine d'un job en `validation_humaine` : `supprimer_iso` / `conserver_iso` (D4/D11) |
| POST | `/iso/param` | Bascule `keep_iso` (D4) |
| GET | `/api/iso/etats` | JSON : jobs + ISO (auto-actualisation de la page) |

Déroulé (statuts `iso_jobs`) : `attente` → `en_cours` (sacd_extract, timeout
2 h) → `verif_integrite` (nb pistes vs TOC, en-têtes DSF lisibles) →
`terminee` (ISO supprimé si vérification OK et `keep_iso` inactif) |
`validation_humaine` (+ litige `doute_iso`, ISO conservé) en cas de doute |
`echec` (ISO conservé). Reprise : interruption → job passé en `echec` au
démarrage (vague 1, P1.2) ; re-cliquer « Extraire » est sûr (sacd_extract
réécrit au même nom).

## 6. Enrichissement MusicBrainz + repli Discogs/Apple (F9, vague 12)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/enrichissement` | Liste des albums éligibles (incomplets, quarantaine, sans pochette) — onglets Tous / Incomplets / Quarantaine / **Exclus** |
| POST | `/enrichissement/{id}/rechercher` | Recherche MusicBrainz (1 req/s, retries, repli titre seul) ; si rien : repli **Discogs** (nécessite `DISCOGS_TOKEN`, sinon la source est ignorée) puis **Apple Search** (métadonnées d'album seulement) — chaque candidat porte sa `source` → candidats dans la base → 303 vers la vue de comparaison |
| GET | `/enrichissement/album/{id}` | Vue de comparaison : diff côte à côte, score, **source du candidat**, sélection par champ (cases), boutons Valider / Rejeter / **Laisser tel quel** |
| POST | `/enrichissement/album/{id}/valider` | Écriture des champs cochés : tags + MBID (**MusicBrainz uniquement** — D1, frames TXXX **préservées** — vague 1, P1.1) + base + journal ; pochette cochée → téléchargement CAA ou URL de la source de repli (D3) ; **sortie de quarantaine automatique** après validation (cadrage §9.6, actée vague 3) |
| POST | `/enrichissement/album/{id}/rejeter` | Passe les candidats `en_attente` en `rejete` (aucune écriture fichier) |
| POST | `/enrichissement/{id}/exclure` | « Laisser tel quel » : flag `enrich_exclu` — sortie de la liste, réversible, sans écriture fichier |
| POST | `/enrichissement/{id}/inclure` | Réinclusion (lève le flag) |
| GET | `/api/enrichissement/etats` | JSON : compteurs par onglet |

Règle : **aucune écriture sans validation humaine** (F9.4). Sortie de
quarantaine : déplacement `Music/_a_classer/...` → `Music/<Genre>/<Artiste>/<Album>`
(genre de repli « Divers », composants assainis anti-traversée — vague 2, P2.3) ;
conflit de destination → aucun déplacement, litige créé, l'album reste en
quarantaine (D11). C'est le **seul déplacement** effectué par l'application.

Vague 12 : les identifiants Discogs/Apple (préfixés `discogs:`/`apple:`)
ne sont **jamais** écrits dans les tags ni dans `albums.mbid` — seul
MusicBrainz écrit des MBID (D1). Le journal `tag_writes` porte la source
de chaque écriture (manuel/musicbrainz/import/discogs/apple, filtre Journal).

## 7. Litiges, doublons, corbeille (F7, F10, D11)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/litiges` | Vue unique : compteurs par type, litiges ouverts avec action, jobs en cours (auto-actualisation), **bouton « Purger la corbeille » inactif tant qu'un litige est ouvert** |
| POST | `/litiges/{id}/resoudre` | Actions : `conserver_a`/`conserver_b` (le perdant → corbeille), `exclure_catalogue` (fichier intact), `corbeille` (fichier → corbeille), `ignorer` — **le nom de l'action prime sur le paramètre cible** (vague 6) |
| POST | `/doublons/hash` | Job de hash SHA-256 (tronqué 64 hex) des pistes non hashées — en arrière-plan |
| POST | `/litiges/{id}/mesurer` | Job de mesure LRA/LUFS (ffmpeg ebur128, DSD→PCM) des pistes du litige |
| POST | `/corbeille/purge` | **409 tant qu'un litige est ouvert** + confirmation obligatoire ; purge réelle de `Music/_corbeille/` |
| GET | `/api/doublons` | Déclenche l'analyse (détecte doublons par titre puis par hash, orphelins) — résultat immédiat |
| POST | `/api/doublons/analyzer` | Job hash (JSON) |
| POST | `/api/doublons/measure` | Job mesure (JSON) |
| POST | `/api/corbeille/purge` | JSON : purge (mêmes règles que la route HTML) |
| POST | `/api/litiges/{id}` | JSON : résolution (mêmes règles) |
| GET | `/api/doublons/etats` | JSON : compteurs litiges/corbeille/jobs (auto-actualisation) |

Le rapport d'analyse est **mémoïsé 5 minutes** (vague 2, P3.1) : la visite de la
vue ne recalcule pas à chaque coup le self-join sur 28 000 pistes ; toute
mutation invalide le cache. La corbeille est mémoïsée de même (vague 2, P3.5).

## 8. Indexation (F1) — scan complet (A) et scan rapide (B)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/indexation` | Page Maintenance : compteurs, boutons des deux scans, jobs en cours (auto-actualisation 5 s), historique |
| POST | `/indexation/scan` | `mode=rapide` ou `mode=complet` — crée un job en arrière-plan, refus si un scan est déjà actif |

Comportement (module `src/mlm/scan.py`) :
- **Scan rapide** : seul les fichiers nouveaux ou modifiés (mtime + taille,
  colonnes `tracks.mtime`/`taille`) sont re-lus ; les autres conservent leur
  ligne et leur état calculé (hash, lra, lufs).
- **Scan complet** : re-lit les tags de tous les fichiers (re-synchronisation
  totale). Les valeurs calculées ne sont réinitialisées que si mtime ou taille
  change.
- Piste modifiée : mise à jour **sur place** (même id) — les litiges et le
  journal qui la référencent restent valides. Échec de lecture : la ligne
  précédente est conservée (jamais de perte de données catalogue).
- `Music/_corbeille` n'est pas indexé ; les fichiers disparus du disque sont
  retirés du catalogue (albums vides supprimés, candidats et images inclus).
- `iso_files` mis à jour (nouveaux ISO `detecte`, disparus `manquante`).
- Un seul scan à la fois ; job repris en `echec` au redémarrage (vague 1,
  P1.2). Horodatages dans `settings` (`scan_last_rapide`/`scan_last_complet`).

## 9. Écrans

| Écran | Contenu |
|---|---|
| Tableau de bord (`/`) | Compteurs, bannières (rescan LMS), accès rapide |
| Artistes (`/artistes`) | Index A-Z (filtrage JS par initiale, vague 1 P0.5) |
| Fiche artiste | Albums de l'artiste (pochette, année, statut) |
| Fiche album | Pochette, tableau des pistes (format d'échantillonnage, durée, statut), boutons Éditer / Enrichir |
| Édition (`/albums/{id}/editer`) | Formulaire album + formulaires pistes (un `<form>` par `<tr>`, vague 1 P0.1) |
| Journal (`/journal`) | Historique D7 filtrable, bouton d'annulation par ligne |
| Recherche (`/recherche`) | Zone + filtres, résultats albums/pistes |
| ISO (`/iso`) | Table des ISO + jobs + paramètre « Conserver les ISO » |
| Enrichir (`/enrichissement`) | Onglets d'éligibilité, comparaison côte à côte, sélection par champ |
| Litiges (`/litiges`) | File unique des litiges, comparaison doublons (LRA/LUFS), purge corbeille conditionnée |

Principes UI : messages d'action en bandeau de page (jamais de JSON navigué) ;
confirmations par case obligatoire pour les actions destructrices (jamais par
timeout) ; compteurs litiges/quarantaine permanents dans la navigation.
