# Operations

All commands run on the VM, from the repo folder.

## Start, check, stop

```bash
docker compose up -d --build --wait     # build the platform image and start everything
scripts/smoke-test.sh                   # end-to-end check (removes its test data)
docker compose ps                       # health of each service
docker compose logs -f ingestion        # e.g. why a message was rejected
docker compose down                     # stop (data volumes stay); "down -v" deletes all data
```

## Stations

```bash
scripts/add-station.sh aq PGB           # creates login aq.PGB and prints its password
scripts/remove-station.sh aq PGB        # removes the login; its data stays
```

Device settings: host `mqtt.<DOMAIN>`, port 8883, TLS on, user `aq.PGB`, topic `aq/PGB/measurements`
([user guide](user-guide.md#connect-a-new-station)).

## Projects

Adding or changing a project is a pull request to `projects/` ([Projects](projects.md)). After the deploy,
`migrate` updates the schema at start; then create the station logins.

## Forecasts

```bash
docker compose logs -f scheduler                         # each run: forecast / skipped / failed per station
docker compose exec scheduler mrh-services forecast-once aq   # one round now (e.g. after a promotion)
docker compose logs -f forecaster-aq                      # model loads ("loading aq-co2-PGB version 7")
```

A station is skipped (logged with the reason) while its window misses a step or a value (missing or out of
range), or while it has no model at `champion` yet. The dashboard panel "Forecast delayed" lists such stations.

## API keys

```bash
docker compose run --rm migrate api-key create partner-utec --project aq   # prints the key once: hand it over
docker compose run --rm migrate api-key list
docker compose run --rm migrate api-key revoke partner-utec
docker compose logs -f api                                                 # errors (no access log)
```

Details, endpoints and the rate limit: [Forecast API](api.md).

## MLflow logins

```bash
scripts/add-mlflow-user.sh alice            # prints the password; Caddy reloads, no restart
scripts/add-mlflow-user.sh alice --remove
```

Models arrive through the project's publish step (one version, alias `challenger`, about 1 MB) and become
`champion` through its promote step ([user guide](user-guide.md#publish-a-trained-model-developers)). Roll back by
pointing `champion` at the previous version (MLflow UI → model → version → aliases). Either way the forecaster
follows within a minute, and `<project>.models` records which version served when.

## Backups and restore

The `backup` service writes `BACKUP_DIR/<UTC time>/postgres.sql.gz` and `mlartifacts.tar.gz` every day and
deletes copies older than `BACKUP_KEEP_DAYS`. The VPS has one disk, so **copy the backups off the VM**: the
local VM pulls them over Tailscale (`rsync -a deploy@mrh-vps.<tailnet>.ts.net:/opt/mrh_services/backups/ ...`),
and provider snapshots help if your plan has them.

Restore on a fresh stack (test it on the local VM):

```bash
docker compose up -d db mlflow --wait
gunzip -c backups/<time>/postgres.sql.gz | docker compose exec -T db psql -U postgres
docker compose run --rm --no-deps -v "$PWD/backups/<time>:/restore:ro" --entrypoint sh \
  mlflow -c "tar -xzf /restore/mlartifacts.tar.gz -C /mlartifacts"
docker compose up -d --wait
```

## Updates

Change a pinned image version in `compose.yaml` (or `mlflow/Dockerfile`) in a pull request; CI runs the smoke
test. Deploys will be automatic (merge → deploy over Tailscale, see [Deployment set-up](deployment-setup.md));
until then, on the VM:

```bash
git pull && docker compose up -d --build --wait && scripts/smoke-test.sh
```

## Certificates

Caddy renews certificates by itself. Mosquitto loads its copy at start; the weekly systemd timer from
`bootstrap-vm.sh` runs `scripts/reload-mqtt-cert.sh`.

## Logs and disk

`docker compose logs -f <service>`; each container keeps at most 3 × 10 MB. Sensor data is small (a station
sending every minute produces about 50 MB a year before compression). After updates, `docker image prune` frees
old images; keep the previous platform tag for rollback.
