#!/usr/bin/env bash
# Create or update the MQTT login of one station of a project. User name: <project>.<station>.
# The ACL lets it publish only to <project>/<station>/measurements.
#   scripts/add-station.sh aq PGB            # prints a new random password
#   scripts/add-station.sh aq PGB 's3cret'   # sets a given password
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."

project=${1:?usage: add-station.sh PROJECT STATION [PASSWORD]}
station=${2:?usage: add-station.sh PROJECT STATION [PASSWORD]}
[[ -f projects/$project/project.yaml ]] || { echo "unknown project '$project' (no projects/$project/project.yaml)" >&2; exit 2; }
[[ $station =~ ^[A-Za-z0-9_-]{1,64}$ ]] || { echo "station ID: letters, digits, _ and - only" >&2; exit 2; }
password=${3:-$(openssl rand -base64 18)}
user="$project.$station"

docker compose exec -T -e U="$user" -e P="$password" -e T="$project/$station/measurements" mosquitto sh -c '
    set -e
    auth=/mosquitto/auth
    mosquitto_passwd -b "$auth/passwd" "$U" "$P"
    grep -qx "user $U" "$auth/stations.acl" || printf "user %s\ntopic write %s\n" "$U" "$T" >> "$auth/stations.acl"
    cat /mosquitto/config/acl.base "$auth/stations.acl" > "$auth/acl"
    chown mosquitto:mosquitto "$auth"/* && chmod 0600 "$auth"/*
    kill -HUP 1'
echo "station $station of $project: user '$user', password '$password', topic $project/$station/measurements"
