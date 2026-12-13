# 02 — API et frontend

Le backend FastAPI sert à la fois les **pages HTML (HTMX)** et les **endpoints JSON** : un même endpoint renvoie HTML (fragment HTMX) ou JSON selon l'en-tête `Accept` (negotiation simple : `hmx-request: true` → JSON, sinon HTML). Pas de SPA, pas de build frontend : un seul serveur, un seul déploiement.

## 1. Conventions

- Préfixe `/api` pour tout ; base `http://127.0.0.1:8080`
- Pagination : `?page=` / `?per_page=` (défaut 50), réponse JSON avec `total`, `page`, `per_page`
- Dates : ISO 8601 UTC
- Erreurs : format unique
  ```json
  {"detail": "message lisible", "code": "CODE_MACHINE", "contexte": {...}}
  ```
  Codes machine stables : `FICHIER_MANQUANT`, `FICHIER_VERROUILLE`, `ESPACE_INSUFFISANT`, `JOB_EN_COURS`, `MBID_INTRUVABLE`, `CANDIDAT_OBSOLETE`, `ISO_NON_SACD`, `PERMISSION_REFUSEE` (le conteneur tourne en user non root mais possède le volume ; le code reste prévu pour les fichiers en lecture seule)
- Toute mutation de tags passe par le journal (D7) ; le JSON de réponse de mutation inclut `tag_writes: [ids]`
- Après un job ISO terminé ou un lot de tags écrit : `params.lms_rescan_fait = false` → les pages affichent la bannière de rescan LMS (D10)

## 2. Catalogue et navigation (F2)

| Méthode | Endpoint | Rôle |
|---|---|---|
| GET | `/api/catalogue` | Page d'accueil : compteurs globaux (albums, pistes, par format, par statut), bannière LMS, compteurs quarantaine/incomplets |
| GET | `/api/genres` | Liste des genres (premier niveau de l'arborescence) |
| GET | `/api/genres/{genre}` | Albums du genre, avec statut, pochette, n_pistes |
| GET | `/api/albums/{id}` | Fiche album : pistes triées par disque/piste, pochette, statut, liens (ISO source, candidat enrichissement) |
| GET | `/api/artists` / `/api/artists/{id}` | Index des artistes / fiche artiste (ses albums) |
| GET | `/api/quarantaine` | Albums/pistes en statut quarantaine (F5/D5) |
| GET | `/api/iso` | Vue ISO : liste des ISO détectés (D9), statut, taille, bouton « extraire », indicateur espace disque |
| GET | `/api/anomalies` | Vue F7 : fichiers manquants, images orphelines, albums sans image, pistes orphelines |

Paramètres de filtre communs : `?statut=`, `?format=`, `?genre=`, `?annee_de=&annee_a=`, `?q=` (plein texte, voir §3).

## 3. Recherche (F3)

| Méthode | Endpoint | Rôle |
|---|---|---|
| GET | `/api/recherche?q=&genre=&statut=&format=` | Plein texte (titre, compositeur, artiste, album) via FTS5 + filtres combinés. Résultats groupés albums/pistes, score de pertinence |

Exemple : `GET /api/recherche?q=blue+pillow&genre=Jazz&format=dsf`.

## 4. Édition des métadonnées (F4)

| Méthode | Endpoint | Rôle |
|---|---|---|
| GET | `/api/albums/{id}/edition` | Formulaire d'édition album (champs D2, pochette) |
| PATCH | `/api/albums/{id}` | Écriture des champs album → tags FLAC/WAV/DSF **de tous les fichiers de l'album** + journal (D7) |
| PATCH | `/api/tracks/{id}` | Écriture des champs piste → tag du fichier + journal |
| POST | `/api/albums/{id}/pochette` | Association/remplacement de la pochette externe ; `?integree=true` intègre aussi l'image dans les tags (FLAC block picture, WAV/DSF APIC) |
| POST | `/api/batch` | Édition en masse : `{cibles: ["track:12", "album:34"], champs: {...}, champ_uniques: {}}` — un lot = un job court, journalisation par écriture |

Règle d'écriture : un champ à valeur vide dans le payload **ne supprime pas** le tag existant (suppression explicite par `supprimer: ["champ"]`). En cas de blocs de tags multiples incohérents sur un fichier, la politique par format s'applique (cadrage §7, confirmée par le doc 04 pour WAV).

## 5. File de jobs (transversal)

| Méthode | Endpoint | Rôle |
|---|---|---|
| GET | `/api/jobs` | File : jobs en attente, en cours (progression), terminés (24 h) |
| GET | `/api/jobs/{id}` | Détail d'un job : statut, progression, log (500 dernières lignes), détail d'erreur |
| POST | `/api/jobs/{id}/annuler` | Annulation (interdit en cours de suppression d'ISO : point de non-retour) |

Séquentiel : un seul job à la fois (extraction ISO, lots de tags, calcul de hash, scan complet). Lancer un job alors qu'un autre est en cours → code `JOB_EN_COURS`, il file en attente.

## 6. Module ISO (F8)

| Méthode | Endpoint | Rôle |
|---|---|---|
| POST | `/api/iso/{id}/extraire` | Démarre le job : vérifie l'espace disque (capacité ≥ taille ISO × 3 + marge) → code `ESPACE_INSUFFISANT` sinon |
| POST | `/api/iso/{id}/validation` | Validation humaine de la suppression de l'ISO (D4) : `{decision: "supprimer" \| "conserver"}` |
| POST | `/api/quarantaine/{album_id}/classer` | Sortie de quarantaine (D5) : après enrichissement validé, déplacement de `Music/_a_classer/...` vers `Music/<Genre>/Artiste/Album` (genre de repli « Divers ») ; mise à jour des chemins en base ; bannière LMS |

Déroulé d'un job d'extraction (statuts de `iso_jobs`) :
1. `attente` → `en_cours` : `sacd_extract` (processus enfant, log capturé) écrit dans `Music/_a_classer/<Artiste|nom-ISO>/<Album|nom-ISO>/NN - Titre.dsf`
2. `verif_integrite` : nb pistes = TOC, en-têtes DSF lisibles, tailles cohérentes
3. Si vérification OK **et** `params.conserver_iso = false` **et** aucun doute (les 3 critères passent strictement) : suppression de l'ISO → `terminee`, `iso_supprime = 1`
4. Si conservation paramétrée ou **doute** (un critère échoue de peu, ex. piste en moins) : `validation_humaine` — l'utilisateur tranche via `/api/iso/{id}/validation`
5. Si échec dur (ISO illisible, sacd_extract en erreur) : `echec`, détail dans `iso_jobs.detail`, ISO conservé
6. Reprise : au boot, un job `en_cours`/`suspendue` est relancé ; les pistes déjà écrites sont comptées (pas de doublon)

## 7. Enrichissement MusicBrainz (F9)

| Méthode | Endpoint | Rôle |
|---|---|---|
| GET | `/api/enrichissement/incomplets` | Liste des albums incomplets + quarantaine, avec existence d'un candidat |
| POST | `/api/albums/{id}/enrichissement/rechercher` | Lancement de la recherche (asynchrone, job `autre`) : MBID existant → lookup direct ; sinon artiste+titre ; sinon noms de fichiers. Renseigne `enrich_candidates` |
| GET | `/api/albums/{id}/enrichissement` | Vue de validation : diff côte à côte (actuel vs proposé), score, candidates multiples, cases par champ |
| POST | `/api/albums/{id}/enrichissement/valider` | `{mbid, champs: {nom: valeur}}` — sélection par champ : seuls les champs cochés sont écrits. Écrit tags (D1, D2) + journal (D7) + base. Pochette cochée → téléchargement Cover Art Archive (D3) |
| POST | `/api/albums/{id}/enrichissement/rejeter` | `{mbid, raison}` — statut `rejete` |
| POST | `/api/albums/{id}/enrichissement/sans-candidat` | Marque l'album « sans candidat » : plus de recherche automatique tant que l'utilisateur ne relance pas |

Règle : **aucune écriture sans appel `valider`** (cadrage F9.4). La validation alimente aussi la sortie de quarantaine (l'album validé sort de `Music/_a_classer/` uniquement via `/api/quarantaine/{id}/classer`, pas automatiquement — l'utilisateur garde la main sur le déplacement).

## 8. Litiges (F10) et doublons/orphelins (F7)

**File centrale des litiges** — tout ce qui demande une décision humaine (D11) :

| Méthode | Endpoint | Rôle |
|---|---|---|
| GET | `/api/litiges?statut=ouvert&type=doublon` | File des litiges (compteur global renvoyé dans chaque réponse d'API) |
| GET | `/api/litiges/{id}` | Détail : description, entités, comparaison côte à côte (doublons : **format d'échantillonnage, Dynamic Range (LRA R128)**, durée, complétude des tags) |
| POST | `/api/litiges/{id}` | `{action: "conserver_a" \| "conserver_b" \| "exclure_catalogue" \| "corbeille" \| "ignorer", confirme: bool}` — résolution individuelle ; `corbeille` = déplacement vers `Music/_corbeille/` (jamais de purge disque par l'application) |

**Doublons et orphelins** (alimente la file des litiges) :

| Méthode | Endpoint | Rôle |
|---|---|---|
| POST | `/api/doublons/analyzer` | Job de calcul des hash (SHA-256) des pistes non hashées ; séquentiel, en arrière-plan |
| POST | `/api/doublons/measure` | Job de mesure **LRA (R128) + loudness intégrée** des pistes concernées (décodage `ffmpeg`, DSD→PCM ; séquentiel, en arrière-plan) — alimente la comparaison des doublons (D11) |
| POST | `/api/corbeille/purge` | Purge de `Music/_corbeille/` : **refusé (409) tant qu'un litige est ouvert** ; actif uniquement quand la file est intégralement résolue ; confirmation obligatoire (`confirme: true`) (D11) |
| GET | `/api/doublons` | Rapport : paires de hash identiques, pistes de même titre/album en formats mixtes, images orphelines, albums sans image, fichiers manquants (D6) — crée les issues correspondantes |

Règles : aucune action en masse (D6, D11) ; toute résolution est journalisée (`tag_writes` + `issues.resolu_le`) ; le compteur de litiges ouverts est visible en permanence dans la navigation (comme le compteur de quarantaine).

## 9. Administration

| Méthode | Endpoint | Rôle |
|---|---|---|
| POST | `/api/admin/reindex` | Rescan complet (reconstruit la base) |
| POST | `/api/admin/scan-incremental` | Scan incrémental (dépôt de nouveaux fichiers, F6) |
| GET | `/api/admin/params` / PUT | Lecture/écriture de `params` (conserver_iso, chemins, user_agent…) |
| POST | `/api/admin/sauvegarde` | Déclenche une sauvegarde SQLite immédiate |
| GET | `/api/admin/sante` | `integrity_check`, espace disque, état du worker, dernière sauvegarde |

Le scan incrémental (F6) tourne aussi automatiquement toutes les 30 min (paramétrable) : nouveaux fichiers sous `Music/` → indexés ; `Music/_depot_iso/` non vide → alerte dans la vue ISO (D9).

## 10. Écrans frontend (HTMX)

| Écran | Contenu principal | HTMX |
|---|---|---|
| Catalogue | Compteurs, bannières (LMS, quarantaine), liens genres/quarantaine/ISO/anomalies | `hx-get` sur les compteurs pour rafraîchir sans recharger |
| Genre / Artiste | Liste d'albums (pochette, titre, année, statut, n_pistes) | pagination `hx-get` |
| Fiche album | Pochette, tableau des pistes, boutons : éditer, rechercher (F9), journal des écritures | `hx-patch` sur le formulaire d'édition en place |
| Recherche | Zone + filtres, résultats groupés | `hx-get` |
| ISO | Table des ISO : taille, statut, progression du job, boutons extraire/valider/conserver | `hx-get` auto-actualisation du job en cours (`hx-trigger="every 2s"`) |
| Enrichissement | Vue diff côte à côte, cases par champ, score, candidates | `hx-post` valider/rejeter, rechargement de la vue |
| Litiges | File unique : liste des litiges ouverts par type, comparaison côte à côte (format d'échantillonnage, DR/LRA, durée, tags), action individuelle avec confirmation ; **bouton « Purger la corbeille » inactif tant qu'un litige est ouvert** | `hx-post` par action, compteur global dans la navigation |
| Jobs | File, progression, logs | auto-actualisation |
| Administration | Paramètres, boutons scan/sauvegarde, santé | formulaires classiques |

Principes UI : une bannière permanente de rescan LMS quand `lms_rescan_fait = false` ; les compteurs de quarantaine **et de litiges** ouverts visibles sur toutes les pages ; les actions destructrices (suppression ISO, corbeille, rescan complet) ont une case « je confirme » qui doit être cochée — jamais de confirmation par timeout. Rappel D11 : aucune suppression sans validation humaine.
