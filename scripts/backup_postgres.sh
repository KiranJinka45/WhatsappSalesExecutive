#!/usr/bin/env bash
set -euo pipefail

# Closely AI — Automated PostgreSQL Backup & Verification Script
# Usage: DATABASE_URL="postgresql://..." ./scripts/backup_postgres.sh [output_dir]

BACKUP_DIR="${1:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%d_%H%M%SZ)"

if [[ -z "${DATABASE_URL:-}" ]]; then
  echo "ERROR: DATABASE_URL environment variable is required." >&2
  exit 1
fi

mkdir -p "${BACKUP_DIR}"
RAW_DUMP="${BACKUP_DIR}/closely_db_${TIMESTAMP}.dump"
CHECKSUM_FILE="${RAW_DUMP}.sha256"

echo "[backup] Starting pg_dump -> ${RAW_DUMP}"
pg_dump "${DATABASE_URL}" \
  --format=custom \
  --compress=9 \
  --no-owner \
  --no-acl \
  --file="${RAW_DUMP}"

echo "[backup] Verifying archive readability via pg_restore --list"
pg_restore --list "${RAW_DUMP}" > /dev/null

sha256sum "${RAW_DUMP}" > "${CHECKSUM_FILE}"
echo "[backup] Backup complete: ${RAW_DUMP} ($(du -h "${RAW_DUMP}" | cut -f1))"

echo "[backup] Pruning backups older than ${RETENTION_DAYS} days in ${BACKUP_DIR}"
find "${BACKUP_DIR}" -type f \( -name "closely_db_*.dump" -o -name "closely_db_*.dump.sha256" \) -mtime "+${RETENTION_DAYS}" -delete
