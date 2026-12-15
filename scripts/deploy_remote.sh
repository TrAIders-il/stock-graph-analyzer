#!/bin/sh
# Deploy one CI-built image on a cloud host. Run by .github/workflows/deploy.yml
# from the host's app directory, after it has copied the compose files, scripts
# and Caddy config there and written .env (APP_IMAGE, COMPOSE_FILE, secrets).
#
#   EXPECTED_VERSION=<full git sha> ./scripts/deploy_remote.sh
#
# Order: refuse a mismatched image -> back up the database (when it is running)
# -> pull -> recreate without building -> wait for health -> verify versions.
# The app entrypoint applies Alembic migrations before Streamlit starts.
set -eu
cd "$(dirname "$0")/.."
: "${EXPECTED_VERSION:?set EXPECTED_VERSION to the full Git SHA being deployed}"
if [ ! -f .env ]; then
  echo "Refusing deploy: .env is missing" >&2
  exit 2
fi
if ! grep -q '^COMPOSE_FILE=' .env; then
  echo "Refusing deploy: COMPOSE_FILE is not set in .env" >&2
  exit 2
fi
image=$(sed -n 's/^APP_IMAGE=//p' .env | tr -d "'\"")
case "$image" in
  *":$EXPECTED_VERSION") ;;
  *)
    echo "Refusing deploy: APP_IMAGE ($image) is not tagged $EXPECTED_VERSION" >&2
    exit 2
    ;;
esac
mkdir -p legacy backups
if [ -n "$(docker compose ps --status running --quiet db 2>/dev/null)" ]; then
  ./scripts/backup_db.sh
  # Keep the 20 newest pre-deploy dumps on the host; off-host backups are separate.
  ls -1t backups/stockanalyzer-*.dump 2>/dev/null | tail -n +21 | xargs -r rm -f
fi
docker compose pull --quiet
docker compose up -d --no-build --remove-orphans --wait --wait-timeout 300
EXPECTED_VERSION=$EXPECTED_VERSION ./scripts/healthcheck.sh
# Nightly off-host backup (02:30 host time, UTC), once its settings are in .env.
if grep -q '^R2_BUCKET=' .env; then
  entry="30 2 * * * cd '$PWD' && sh scripts/backup_offsite.sh >> backups/offsite.log 2>&1"
  if command -v crontab >/dev/null 2>&1; then
    { crontab -l 2>/dev/null | grep -v 'scripts/backup_offsite\.sh' || true
      printf '%s\n' "$entry"; } | crontab -
  else
    echo "::warning::crontab is missing on the host: nightly off-host backups are NOT scheduled"
  fi
fi
printf 'Deployed %s\n' "$EXPECTED_VERSION"
