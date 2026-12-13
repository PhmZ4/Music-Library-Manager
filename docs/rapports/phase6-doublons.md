# Phase 6 — Doublons, orphelins, corbeille : rapport de déploiement

Date : 2026-12-13 · Image v0.6 · Conteneur `mlm` recréé et vérifié.

## 1. Périmètre livré (F7, F10, D6, D11)

- **Détection des doublons** (F7) :
  - doublons **exacts** par hash SHA-256 (tronqué 64 hex) — job « Lancer le hash » (séquentiel, fond)
  - **titres dupliqués dans un même album** (formats mixtes, le cas Tori Amos 1.xx/2.xx) — détectés même avant hash, la proposition se met à jour quand les hash arrivent
- **Orphelins** : images sans album, albums sans image, fichiers manquants (hors corbeille)
- **Comparaison côte à côte** (D11) : format d'échantillonnage (PCM bits/Hertz, DSD64/128/256), **Dynamic Range mesuré (LRA R128 EBU)** et loudness intégrée (LUFS) via `ffmpeg ebur128` (job de mesure, DSD→PCM inclus), durée, complétude des tags (x/7), hash
- **Résolution un à un** (D6, D11) : Conserver A / Conserver B (le perdant passe en corbeille), Exclure A / Exclure B (retrait catalogue, fichier intact), Ignorer
- **Corbeille** : `Music/_corbeille/` — toute « suppression » de l'application est un déplacement (structure préservée) ; **bouton purge inactif tant qu'un litige est ouvert**, confirmation obligatoire, purge réelle uniquement alors
- **Journal** (D7) : chaque résolution écrit dans `tag_writes` (champs fichier, ancienne → corbeille/chemin, source manuel) + `issues.action/resolu_le`

## 2. Résultat sur la bibliothèque réelle (première analyse production)

- **391 litiges ouverts** : 304 anomalies existantes (AppleDouble, FLAC corrompus), **78 doublons détectés**, 9 albums sans image
- Le cas **Tori Amos (A1)** est bien détecté (America, Trouble's Lament, Wild Way, Wedding Day, Weatherman, Unrepentant Geraldines…)
- Analyse de la bibliothèque entière : **0,6 s** (28 083 pistes)
- **À faire** : lancer le job de hash (bouton dans la vue Litiges) pour identifier les doublons exacts parmi les 78 — puis trancher litige par litige avec la comparaison LRA

## 3. Validation (conteneur isolé, port 8090, volume de test dédié)

| Test | Résultat |
|---|---|
| Détection titre dupliqué avant hash | ✅ 2 litiges (corpus « Bonjour » ×2 fichiers différents + copies identiques) |
| Job hash 6/6 | ✅ terminé, ré-analyse : 1 doublon exact + 1 mixte, aucune issue dupliquée |
| Mesure LRA FLAC | ✅ 6,6 dB / -13,5 LUFS et 9,8 dB / -12,8 LUFS (différence exploitable) |
| **Mesure LRA DSF (DSD64)** | ✅ 7,8 dB / -21,9 LUFS — le décodage DSD passe dans l'image (ffmpeg) |
| Page de comparaison | ✅ LRA/LUFS affichés, actions, bouton purge désactivé avec compteur |
| Résolution « Conserver A » | ✅ fichier déplacé en `_corbeille/` (structure préservée), ligne piste supprimée, `n_pistes` recalculé, journal alimenté |
| Purge avec litige ouvert | ✅ 409 « 5 litige(s) ouvert(s) — résolvez-les d'abord (D11) » |
| Purge sans confirmation | ✅ 400 « confirmation obligatoire » |
| Résolutions orphelins (corbeille / exclure / ignorer) | ✅ les 3 chemins |
| Purge confirmée (0 litige) | ✅ 3 fichiers supprimés, 9,37 Mo libérés, 0 fichier restant |
| Idempotence de l'analyse | ✅ 2 re-analyses, aucun litige en doublon |
| `conserver_b` sans paramètre cible | ✅ re-testé après correction (voir §4) : B conservé, A en corbeille |

Zéro écriture sur les fichiers de la bibliothèque réelle pendant les tests (corpus de copies dans `/home/philippe/mlm-p6`, à purger).

## 4. Anomalies détectées et corrigées pendant les tests

1. **Titres dupliqués non hashés non détectés** : la condition `len(hashes) <= 1` excluait aussi le cas « aucun hash » (vide). Corrigé : on ne saute que les groupes au hash **identique** ; la proposition est mise à jour (UPDATE) quand les hash arrivent après coup
2. **`conserver_b` sans `cible` conservait A** : le paramètre `cible` (défaut « a ») écrasait l'action. Corrigé : pour `conserver_a`/`conserver_b`, **le nom de l'action prime** ; `cible` ne sert qu'à `exclure_catalogue`. Re-testé de bout en bout après rebuild
3. **Clé Vorbis « album artist » vs « albumartist »** (erreur du script de test, vérification faite sur l'app) : mutagen ne normalise pas l'espace à l'écriture — un test avait créé deux champs d'album-artiste. Le module `tags.py` de l'application utilise bien `albumartist` (vérifié, pas de correction nécessaire)

## 5. Sauvegarde et résidus

- Sauvegarde de la base production avant recréation du conteneur : `/home/philippe/mlm/data/backup-20261213-p6.db` (intégrité ok, 28 083 pistes)
- Conteneur de test `mlm-test-p6` stoppé
- **À purger** (garde-fou : les suppressions ne peuvent pas passer par l'agent) :
  ```bash
  rm -rf /home/philippe/mlm-p6   # corpus de test (~550 Mo)
  ```

## 6. Usage

1. Menu **Litiges** : carte de synthèse (ouverts, par type, corbeille), boutons job hash / mesure LRA
2. Pour chaque doublon : « Mesurer le Dynamic Range » puis comparer LRA/format/tags et trancher (Conserver A/B, Exclure, Ignorer)
3. Quand plus aucun litige n'est ouvert : le bouton « Purger la corbeille » s'active (case de confirmation obligatoire)
4. Après lots de résolutions : pensez au rescan LMS (bannière)

## 7. État du projet

Phases 1 à 6 livrées. Restantes : documentation finale + sauvegarde automatisée quotidienne (prévue phase 6 du cadrage) — la documentation est faite par ces rapports ; il ne reste que la **cron de sauvegarde** (`sqlite3 .backup` + rétention 7 jours).
