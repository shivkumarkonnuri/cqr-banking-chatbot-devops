#!/bin/bash

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

# PostgreSQL backup configuration
CONTAINER_NAME="cqr-postgres"
DB_NAME="cqr_dev"
DB_USER="cqr_dbuser"

BACKUP_DIR="backups/postgres"
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
BACKUP_FILE="${BACKUP_DIR}/${DB_NAME}_${TIMESTAMP}.dump"

mkdir -p "$BACKUP_DIR"

echo "Starting PostgreSQL backup..."

TEMP_FILE="${BACKUP_FILE}.tmp"

cleanup() {
    if [[ -f "$TEMP_FILE" ]]; then
        rm -f "$TEMP_FILE"
        echo "Temporary backup file cleaned up."
    fi
}

trap cleanup EXIT

echo "Creating backup: $TEMP_FILE"

docker exec "$CONTAINER_NAME" pg_dump \
    -U "$DB_USER" \
    -d "$DB_NAME" \
    -F c \
    > "$TEMP_FILE"

docker exec -i "$CONTAINER_NAME" pg_restore --list \
    < "$TEMP_FILE" > /dev/null

mv "$TEMP_FILE" "$BACKUP_FILE"

echo "Backup completed and validated successfully."
echo "Backup location: $BACKUP_FILE"

echo "Applying backup retention policy..."

find "$BACKUP_DIR" \
    -maxdepth 1 \
    -type f \
    -name "${DB_NAME}_*.dump" \
    -printf '%T@ %p\n' |
    sort -rn |
    tail -n +8 |
    cut -d' ' -f2- |
    while IFS= read -r old_backup; do
        rm -f -- "$old_backup"
        echo "Deleted old backup: $old_backup"
    done

echo "Backup retention completed."
