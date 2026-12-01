#!/bin/sh
# Verify the database, app and radar worker, and that both containers run the
# expected build. The expected build is EXPECTED_VERSION when set (cloud hosts,
# which have no git checkout: the deploy workflow passes the SHA it deployed),
# otherwise the host's git HEAD (the NUC).
set -eu
docker compose exec -T db pg_isready \
  --username "${POSTGRES_USER:-stockapp}" \
  --dbname "${POSTGRES_DB:-stockanalyzer}"
curl --fail --silent --show-error "http://127.0.0.1:${APP_PORT:-8501}/_stcore/health"
docker compose exec -T radar-worker \
  python -m stockanalyzer.radar_worker --healthcheck
if [ -n "${EXPECTED_VERSION:-}" ]; then
  expected_label="Expected APP_VERSION"
  expected_version=$EXPECTED_VERSION
else
  expected_label="Host git HEAD"
  expected_version=$(git rev-parse HEAD)
fi
app_version=$(docker compose exec -T app printenv APP_VERSION)
worker_version=$(docker compose exec -T radar-worker printenv APP_VERSION)
printf '\n%s: %s\n' "$expected_label" "$expected_version"
printf 'App APP_VERSION: %s\n' "$app_version"
printf 'Radar worker APP_VERSION: %s\n' "$worker_version"
case "$expected_version:$app_version:$worker_version" in
  *[!0-9a-f:]*)
    echo "Engineering version mismatch: expected three matching full Git SHAs" >&2
    exit 1
    ;;
esac
if [ "${#expected_version}" -ne 40 ] || [ "${#app_version}" -ne 40 ] || \
   [ "${#worker_version}" -ne 40 ]; then
  echo "Engineering version mismatch: expected three matching full Git SHAs" >&2
  exit 1
fi
if [ "$expected_version" != "$app_version" ] || [ "$expected_version" != "$worker_version" ]; then
  echo "Engineering version mismatch: expected build, app, and radar worker differ" >&2
  exit 1
fi
printf '\nApplication, database, and radar worker are healthy.\n'
if command -v tailscale >/dev/null 2>&1; then
  tailscale serve status 2>/dev/null || sudo tailscale serve status
fi
