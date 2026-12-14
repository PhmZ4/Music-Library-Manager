# Sauvegarde mensuelle de la base — mise en place (phase 6b)

Date : 2026-12-14 · Statut : déployée sur le serveur

## Objectif

Conserver un instantané mensuel vérifié de la base SQLite
(`/home/philippe/mlm/data/mlm.db`), unique fichier de données de
l'application (catalogue, litiges, journal des écritures, jobs).

La cadence **mensuelle** a été choisie par le commanditaire (le scan
complet de la bibliothèque reste toujours possible comme plan B,
~2,5 min ; la sauvegarde protège les données cumulées : journal,
statuts, résolutions de litiges, jobs ISO).

## Mécanisme

- **Script** : `scripts/backup.sh` (source de vérité dans le repo),
  déployé sur le serveur à `/home/philippe/mlm/bin/backup.sh`
- **Méthode** : `sqlite3 .backup` — API *online backup* de SQLite,
  cohérente même sur une base **WAL** active (contrairement à un `cp`
  binaire, qui pourrait capturer une base incohérente si un journal
  WAL n'est pas checkpointé)
- **Vérification** : après chaque sauvegarde, `PRAGMA integrity_check`
  sur la copie + comptage des pistes. Une copie non conforme est
  supprimée et le script sort en erreur (visible dans le log)
- **Rétention** : 12 sauvegardes conservées (≈ 12 mois), les plus
  anciennes supprimées automatiquement (`MLM_BACKUP_KEEP` pour changer)

## Planification

```cron
# crontab -u philippe (vérifier : crontab -l)
0 4 1 * * /home/philippe/mlm/bin/backup.sh
```

Le 1er de chaque mois à 04:00. Jour et heure modifiables librement.

## Emplacements

| Élément | Chemin |
|---|---|
| Base de production | `/home/philippe/mlm/data/mlm.db` |
| Sauvegardes | `/home/philippe/mlm/backups/mlm-backup-AAAAJJJJ-HHMMSS.db` |
| Journal des exécutions | `/home/philippe/mlm/backups/backup.log` |
| Script (serveur) | `/home/philippe/mlm/bin/backup.sh` |

Chaque sauvegarde pèse ~11 Mo (base de 28 083 pistes) ; 12 copies ≈ 135 Mo.

## Exécution manuelle (à tout moment)

```bash
/home/philippe/mlm/bin/backup.sh
tail -5 /home/philippe/mlm/backups/backup.log
```

## Restauration (si jamais nécessaire)

La restauration rétablit l'état de la base à la date de la sauvegarde.
Les fichiers audio, jamais modifiés par l'application, ne sont pas
concernés.

```bash
# 1) Arrêter le conteneur (évite toute écriture pendant la restauration)
docker stop mlm

# 2) Conserver la base en défaut
cp /home/philippe/mlm/data/mlm.db /home/philippe/mlm/data/mlm.db.defect-$(date +%s)

# 3) Poser la sauvegarde choisie
cp /home/philippe/mlm/backups/mlm-backup-AAAAJJJJ-HHMMSS.db /home/philippe/mlm/data/mlm.db
rm -f /home/philippe/mlm/data/mlm.db-wal /home/philippe/mlm/data/mlm.db-shm

# 4) Vérifier
sqlite3 /home/philippe/mlm/data/mlm.db "PRAGMA integrity_check;"
sqlite3 /home/philippe/mlm/data/mlm.db "SELECT count(*) FROM tracks;"

# 5) Redémarrer
docker start mlm
```

En dernier recours (base illisible) : re-scan complet via
`src/mlm_index.py` (~2,5 min), au prix du journal des écritures et des
statuts accumulés.

## Limites assumées

- Les sauvegardes sont sur le **même disque système** que la base :
  elles protègent contre la corruption logicielle et les erreurs
  d'usage, pas contre une panne matérielle du disque système
- Les sauvegardes datent de **1 mois maximum** (cadence mensuelle) :
  les modifications intermédiaires ne sont pas récupérables, mais la
  base reste entièrement reconstructible par re-scan
