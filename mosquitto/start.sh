#!/bin/sh
# Entry point of the mosquitto container (runs as root, then mosquitto drops to its user).
# 1. Wait for Caddy's certificate for mqtt.<DOMAIN> and copy it where mosquitto can read it.
# 2. Create or update the internal ingest user.
# 3. Build the ACL from acl.base and the stations added by scripts/add-station.sh.
set -eu

name=$(basename "$MQTT_CERT_DIR")   # mqtt.<DOMAIN>: Caddy names the files after the host
for _ in $(seq 1 60); do
    [ -f "$MQTT_CERT_DIR/$name.crt" ] && break
    echo "waiting for certificate $MQTT_CERT_DIR/$name.crt"
    sleep 2
done
mkdir -p /mosquitto/certs
cp "$MQTT_CERT_DIR/$name.crt" /mosquitto/certs/cert.pem
cp "$MQTT_CERT_DIR/$name.key" /mosquitto/certs/key.pem

auth=/mosquitto/auth
[ -f "$auth/passwd" ] || install -m 0600 /dev/null "$auth/passwd"
[ -f "$auth/stations.acl" ] || install -m 0600 /dev/null "$auth/stations.acl"
mosquitto_passwd -b "$auth/passwd" ingest "$MQTT_INGEST_PASSWORD"
cat /mosquitto/config/acl.base "$auth/stations.acl" > "$auth/acl"

chown -R mosquitto:mosquitto /mosquitto/certs "$auth" /mosquitto/data
chmod 0700 /mosquitto/certs "$auth"
chmod 0600 "$auth"/*

exec mosquitto -c /mosquitto/config/mosquitto.conf
