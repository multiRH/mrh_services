#!/usr/bin/env bash
# Load a renewed certificate into mosquitto (Caddy renews it about 30 days before
# expiry; mosquitto reads it at start). bootstrap-vm.sh runs this weekly via systemd.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose restart mosquitto
