#!/usr/bin/env bash
# Create or replace a developer's MLflow login (basic auth in Caddy), or remove it.
#   scripts/add-mlflow-user.sh alice            # prints a new random password
#   scripts/add-mlflow-user.sh alice --remove
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."

user=${1:?usage: add-mlflow-user.sh USER [--remove]}
[[ $user =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || { echo "user: letters, digits, _ . and - only" >&2; exit 2; }
file=secrets/mlflow-users

# Rewrite in place (same inode), because caddy sees the file through a single-file bind mount.
others=$(grep -v "^$user " "$file" || true)
if [[ ${2:-} == --remove ]]; then
    printf '%s\n' "$others" | sed '/^$/d' > "$file.tmp"
    message="removed MLflow user '$user'"
else
    password=$(openssl rand -hex 18)
    hash=$(docker compose exec -T caddy caddy hash-password --plaintext "$password")
    { printf '%s\n' "$others" | sed '/^$/d'; echo "$user $hash"; } > "$file.tmp"
    message="MLflow user '$user', password '$password' (MLFLOW_TRACKING_USERNAME / MLFLOW_TRACKING_PASSWORD)"
fi
cat "$file.tmp" > "$file" && rm "$file.tmp"
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
echo "$message"
