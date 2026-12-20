# Tâche nocturne d'indexation (scan → hash → DR)

La musique ajoutée **hors de l'application** (copie sur le disque USB,
synchronisation depuis un autre poste) est indexée, hashée et mesurée DR
chaque nuit, sans intervention manuelle.

## Chaîne

Chaque nuit à l'heure configurée (défaut **03:00**, heure locale du
conteneur), le module `src/mlm/taches.py` enchaîne trois jobs existants,
strictement séquentiels :

1. **Scan rapide** (`scan.demarrer_scan("rapide")`) — indexe les fichiers
   nouveaux ou modifiés (comparaison mtime + taille). C'est lui qui rend les
   ajouts visibles dans le catalogue.
2. **Hash** (`doublons.lancer_hash()`) — SHA-256 des pistes sans hash
   (nécessaire à la détection de doublons exacts des Litiges).
3. **DR** (`doublons.lancer_dr()`) — mesure LRA/LUFS des pistes sans mesure
   (badges DR du Catalogue, tri par DR, litiges).

Les trois jobs apparaissent sur la page **Indexation → Jobs** comme des
lancements manuels, avec progression et détail.

## Comportement

- **Nuit calme** : le scan ne relit rien, le hash et le DR répondent « rien
  à faire » — la tâche ne coûte que quelques secondes.
- **Job déjà en cours** au déclenchement (lancement manuel, gros job DR) :
  la nuit est **sautée** et reportée au lendemain (log `mlm.taches`).
- **Échec du scan** : chaîne interrompue (le catalogue serait désynchronisé).
  **Échec du hash** : le DR quand même s'exécute (indépendants).
- **Lecture seule sur les fichiers audio** : seule la base SQLite est écrite.
- Les jobs orphelins d'un redémarrage sont passés en « echec » au boot
  (vague 1, P1.2) — la tâche du soir suivant repart proprement.

## Configuration (variables d'environnement du conteneur)

| Variable | Défaut | Rôle |
|---|---|---|
| `MLM_INDEXATION_HOUR` | `3` | heure d'exécution (heure locale du conteneur — en production : UTC, donc 03:00 UTC = 04:00/05:00 à Paris selon la saison) |
| `MLM_INDEXATION_OFF` | *(vide)* | `1` pour désactiver complètement la tâche |

## Observation

- Logs : `docker logs mlm` (logger `mlm.taches`) — prochaine exécution
  planifiée, démarrage/fin de chaque job, sauts de nuit.
- Page **Indexation** : jobs « scan », « hash », « dr » avec horodatages.
- Résumé de chaque nuit dans `mlm.log` (ex. :
  `indexation nocturne terminée : scan ok — hash : rien à faire — DR ok (3 pistes)`).

## Test manuel immédiat

Sans attendre 03:00, la chaîne est lançable à la main depuis n'importe où
dans le conteneur :

```
docker exec mlm python -c "from mlm import taches; print(taches.executer())"
```