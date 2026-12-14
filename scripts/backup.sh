#!/usr/bin/env bash
# =============================================================================
# Sauvegarde mensuelle de la base SQLite — Music-Library-Manager
# -----------------------------------------------------------------------------
# Planification : crontab utilisateur philippe, 1er du mois à 04:00
#   0 4 1 * * /home/philippe/mlm/bin/backup.sh
#
# Méthode : sqlite3 .backup (API online backup) — sûr sur une base WAL active,
# contrairement à un cp binaire. La copie est vérifiée (integrity_check +
# comptage des pistes) avant d'être considérée valide.
#
# Rétention : les N sauvegardes les plus récentes sont conservées (KEEP,
# défaut 12 = 12 mois), les plus anciennes sont supprimées.
#
# Variables d'environnement (optionnelles, pour surcharger) :
#   MLM_DB_PATH      chemin de la base en production
#   MLM_BACKUP_DIR   répertoire des sauvegardes
#   MLM_BACKUP_KEEP  nombre de sauvegardes à conserver
# =============================================================================
set -euo pipefail

DB_PATH="${MLM_DB_PATH:-/home/philippe/mlm/data/mlm.db}"
BACKUP_DIR="${MLM_BACKUP_DIR:-/home/philippe/mlm/backups}"
KEEP="${MLM_BACKUP_KEEP:-12}"
LOG_FILE="${BACKUP_DIR}/backup.log"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
DEST="${BACKUP_DIR}/mlm-backup-${TIMESTAMP}.db"

mkdir -p "${BACKUP_DIR}"

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "${LOG_FILE}"
}

if [[ ! -f "${DB_PATH}" ]]; then
  log "ERREUR : base introuvable : ${DB_PATH}"
  exit 1
fi

# 1) Sauvegarde cohérente (API online backup, WAL-compatible)
sqlite3 "${DB_PATH}" ".backup '${DEST}'"

# 2) Vérification d'intégrité de la copie
INTEG="$(sqlite3 "${DEST}" 'PRAGMA integrity_check;' | head -1)"
NB_PISTES="$(sqlite3 "${DEST}" 'SELECT count(*) FROM tracks;' 2>/dev/null || echo '?')"
if [[ "${INTEG}" != "ok" ]]; then
  log "ERREUR : intégrité de la copie ${DEST} = '${INTEG}' — copie supprimée"
  rm -f "${DEST}"
  exit 1
fi
log "OK : ${DEST} (intégrité ok, ${NB_PISTES} pistes, $(du -h "${DEST}" | cut -f1))"

# 3) Rétention : conserver les KEEP plus récentes, supprimer le reste
mapfile -t VIEUX < <(ls -1t "${BACKUP_DIR}"/mlm-backup-*.db 2>/dev/null | tail -n +$((KEEP + 1)))
for f in "${VIEUX[@]}"; do
  rm -f "${f}"
  log "Rétention : suppression ${f}"
done

exit 0
