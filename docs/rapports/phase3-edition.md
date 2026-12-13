# Rapport de déploiement — Phase 3 : édition des métadonnées, pochettes, journal

Date : 13/12/2026
Branche : `hermes/edition-tags`
Conteneur de production : `mlm` (re-créé avec l'image `mlm:latest` v0.2)

## 1. Périmètre livré

| Fonctionnalité | Statut |
|---|---|
| Édition des métadonnées d'album (titre, artiste, année, genre) | ✅ |
| Édition des métadonnées de piste (titre, n° piste, n° disque, année, genre, compositeur) | ✅ |
| Édition en masse : les champs d'album s'appliquent à toutes les pistes de l'album | ✅ |
| Pochettes : upload → JPEG ≤ 1000 px nommé d'après l'album (D3) | ✅ |
| Pochettes : intégration dans les tags (PICTURE FLAC / APIC DSF-WAV) | ✅ |
| Journal des écritures (D7) : `/journal`, filtrable, total affiché | ✅ |
| Annulation d'une écriture (rétablit la valeur précédente, elle-même journalisée) | ✅ |
| Recalcul des statuts album/piste après édition (incomplet → ok) | ✅ |
| Navigation : onglet « Journal », bouton « Éditer les métadonnées » sur la page album | ✅ |

## 2. Règles de comportement

- **Champ vide dans un formulaire = champ conservé tel quel.** Seuls les champs saisis
  sont écrits. L'effacement d'un champ passe par l'annulation d'une écriture du journal.
- **Idempotence** : réappliquer les mêmes valeurs ne réécrit pas les fichiers
  (comparaison des valeurs, y compris normalisée pour les numéros de piste : « 01 » == « 1 »).
- **Échec partiel** : si l'écriture d'un fichier échoue, l'erreur est signalée par fichier ;
  la base n'est pas corrompue (rollback) ; un retour avec les mêmes valeurs ne réécrit que
  les fichiers ayant échoué (les autres sont détectés à jour).
- **Artistes** : le champ artiste de l'édition d'album fait un find-or-create dans la table
  `artists` et met à jour le rattachement de l'album.
- **Pochettes** : l'ancienne image externe est conservée sur disque (D11, aucune suppression
  automatique). Le chemin stocké dans la base utilise le préfixe hôte (convention de la base).
- **Journal** : une ligne par (fichier × champ) : quand (UTC), entité, champ, ancienne →
  nouvelle valeur, source (`manuel`), chemin fichier. L'annulation est journalisée comme
  une écriture ordinaire : l'historique est complet et lisible.

## 3. Tests effectués (sur un corpus de copies, jamais sur les originaux)

Corpus : 4 pistes copiées dans `/home/philippe/mlm-test/music` (2 FLAC, 2 DSF) + pochette,
base de test dédiée, conteneur de test sur le port 8090 (production intouchée pendant les tests).

| Test | Résultat |
|---|---|
| Édition titre piste FLAC | ✅ vérifié sur disque avec mutagen |
| Annulation de l'écriture (journal) | ✅ valeur d'origine restaurée sur disque |
| Édition album (titre + genre + année) sur 4 pistes FLAC + DSF | ✅ 4/4 fichiers vérifiés sur disque |
| Idempotence du retour après échec partiel | ✅ 2e passage : aucun fichier réécrit |
| Pochette : upload PNG 640×480 | ✅ convertie en JPEG, nommée d'après l'album, ancienne image conservée |
| Intégration pochette FLAC (PICTURE) et DSF (APIC) | ✅ 4/4 fichiers, mime image/jpeg vérifié |
| Service HTTP de la nouvelle pochette | ✅ 200 image/jpeg |
| Base : lignes `tag_writes`, `albums`, statuts | ✅ cohérentes (25 écritures sur le corpus de test) |
| Production après déploiement | ✅ sante ok (28 083 pistes), pages 200, onglet Journal présent |

## 4. Anomalies rencontrées pendant les tests (toutes corrigées)

| # | Anomalie | Correction |
|---|---|---|
| 3.1 | `CVorbisDict` (FLAC) n'a pas de méthode `delall` (API ID3) | suppression via `del tags[cle]` |
| 3.2 | Écriture ID3 : une chaîne brute est refusée (« not a Frame instance ») sur DSF | construction explicite de frames (classes `TIT2`, `TPE1`, …) |
| 3.3 | `ID3.get_frame_name_cls` inexistante dans mutagen 1.48.1 | imports explicites des classes de frames (stables depuis 1.20) |
| 3.4 | `FLAC.pictures` est une propriété en lecture seule | `clear_pictures()` + `add_picture()` |
| 3.5 | Champ vide du formulaire interprété comme « effacer le tag » | règle « vide = conserver » (section 2) |
| 3.6 | Chemin de pochette stocké avec le préfixe conteneur | stockage au préfixe hôte (convention de la base) |
| 3.7 | Numéros de piste « 01 » vs « 1 » signalés comme changement | égalité normalisée (entière) |
| 3.8 | `docker restart` ne remplace pas l'image d'un conteneur (les conteneurs de test couraient sur l'image initiale) | recréation systématique `stop` + `rm` + `run` après build |

## 5. État de la production

- Conteneur `mlm` re-créé avec l'image contenant la phase 3, mêmes flags que la phase 1
  (écoute `127.0.0.1:8080`, volumes musique + données).
- **Sauvegarde de la base effectuée avant re-création** :
  `/home/philippe/mlm/data/backup-20261213.db` (intégrité ok, 28 083 pistes).
- Accès utilisateur inchangé : tunnel SSH `ssh -L 8080:127.0.0.1:8080 philippe@<serveur>`.

## 6. Résidus de test à purger (D11 : à faire par vous ou sur instruction)

- `/home/philippe/mlm-test/` (corpus de test : 4 copies de pistes, base de test, pochettes générées)
- `/home/philippe/mlm/library.db` (ancienne base de la phase 1, toujours en attente de purge depuis le rapport phase 1)

## 7. Limites assumées (pour les phases suivantes)

- L'annulation du journal ne gère pas le champ `pochette` (intégration) : pour revenir en
  arrière sur une intégration, réintégrer l'ancienne pochette via l'upload (l'ancienne image
  externe est conservée, voir règle D11).
- L'édition « en masse » se limite au niveau album (toutes les pistes de l'album). Une édition
  par sélection multiple de pistes sera possible via le module MusicBrainz (phase 5).
- Le rescan LMS reste manuel après lots d'écriture (D10, consigné).
