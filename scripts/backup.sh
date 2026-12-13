#!/bin/sh
# Backup loop of the "backup" service: every BACKUP_INTERVAL_SECONDS, dump all
# databases and archive the MLflow artifacts into /backups/<UTC time>/, and delete
# backups older than BACKUP_KEEP_DAYS. Copy /backups off the VM (or mount object
# storage there) so a lost disk does not take the backups with it.
set -eu

while true; do
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    target="/backups/$stamp"
    mkdir -p "$target"
    if pg_dumpall --clean --if-exists | gzip > "$target/postgres.sql.gz" \
        && tar -czf "$target/mlartifacts.tar.gz" -C /mlartifacts .; then
        echo "backup $stamp done"
    else
        echo "backup $stamp FAILED" >&2
    fi
    find /backups -mindepth 1 -maxdepth 1 -type d -mtime +"$BACKUP_KEEP_DAYS" -exec rm -rf {} +
    sleep "$BACKUP_INTERVAL_SECONDS"
done
