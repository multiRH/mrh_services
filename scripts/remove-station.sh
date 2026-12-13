#!/usr/bin/env bash
# Remove the MQTT login of one station (its data stays in the database).
#   scripts/remove-station.sh aq PGB
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."

project=${1:?usage: remove-station.sh PROJECT STATION}
station=${2:?usage: remove-station.sh PROJECT STATION}
user="$project.$station"

docker compose exec -T -e U="$user" mosquitto sh -c '
    set -e
    auth=/mosquitto/auth
    mosquitto_passwd -D "$auth/passwd" "$U" 2>/dev/null || true
    # Drop the "user U" line and the topic line after it.
    awk -v u="user $U" "\$0 == u { skip = 1; next } skip { skip = 0; next } { print }" \
        "$auth/stations.acl" > "$auth/stations.tmp"
    cat "$auth/stations.tmp" > "$auth/stations.acl" && rm "$auth/stations.tmp"
    cat /mosquitto/config/acl.base "$auth/stations.acl" > "$auth/acl"
    kill -HUP 1'
echo "removed station login '$user'"
