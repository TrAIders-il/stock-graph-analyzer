#!/bin/sh
# Nightly off-host backup of a cloud host: dump the database, encrypt it for the
# backup certificate and upload it to a private Cloudflare R2 (S3) bucket.
#
#   sh scripts/backup_offsite.sh
#
# Installed in the deploy user's crontab by scripts/deploy_remote.sh. Settings come
# from .env (R2_* and BACKUP_CERT_B64, see docs/backup-restore.md). The host holds
# only the public certificate: it cannot decrypt the backups it uploads.
#
# Objects: daily/<stamp>.dump.cms, and monthly/<stamp>.dump.cms on the 1st (UTC).
# The bucket's lifecycle rules delete old ones; this script never deletes.
#
# With BACKUP_PING_URL set (a Healthchecks.io check), every run reports its exit
# status there. The service alerts on a failure, and also when no run reports at all.
set -eu
umask 077
cd "$(dirname "$0")/.."

setting() { sed -n "s/^$1=//p" .env | tr -d "'\""; }

work=
ping_url=$(setting BACKUP_PING_URL)
finish() {
  status=$?
  [ -z "$work" ] || rm -rf "$work"
  # The URL goes through stdin: whoever knows it can send false reports. A failed
  # report never changes the outcome of the backup itself.
  [ -z "$ping_url" ] || printf 'url = "%s/%s"\n' "$ping_url" "$status" | curl --config - \
    --fail --silent --show-error --retry 3 --max-time 30 --output /dev/null ||
    echo "Could not report to the backup monitor" >&2
  exit "$status"
}
trap finish EXIT
trap 'exit 1' INT TERM

endpoint=$(setting R2_ENDPOINT)
bucket=$(setting R2_BUCKET)
key_id=$(setting R2_ACCESS_KEY_ID)
secret=$(setting R2_SECRET_ACCESS_KEY)
cert=$(setting BACKUP_CERT_B64)
if [ -z "$endpoint" ] || [ -z "$bucket" ] || [ -z "$key_id" ] || \
   [ -z "$secret" ] || [ -z "$cert" ]; then
  echo "Off-host backup is not configured in .env" >&2
  exit 2
fi

work=$(mktemp -d)
stamp=$(date -u +%Y%m%dT%H%M%SZ)

docker compose exec -T db pg_dump \
  --username "${POSTGRES_USER:-stockapp}" \
  --dbname "${POSTGRES_DB:-stockanalyzer}" \
  --format=custom --no-owner > "$work/db.dump"
# Refuse to upload a dump that pg_restore cannot read.
docker compose exec -T db pg_restore --list < "$work/db.dump" > /dev/null

printf '%s' "$cert" | base64 -d > "$work/cert.pem"
openssl cms -encrypt -binary -aes-256-gcm -outform DER \
  -in "$work/db.dump" -out "$work/db.dump.cms" "$work/cert.pem"
sha=$(sha256sum "$work/db.dump.cms" | cut -d ' ' -f 1)

upload() {
  # Credentials go through stdin, so they never show in the process list. The
  # signed SHA-256 makes the server refuse a damaged upload.
  printf 'user = "%s:%s"\n' "$key_id" "$secret" | curl --config - \
    --fail --silent --show-error --retry 5 --retry-delay 30 --max-time 600 \
    --aws-sigv4 "aws:amz:auto:s3" --header "x-amz-content-sha256: $sha" \
    --upload-file "$work/db.dump.cms" "$endpoint/$bucket/$1"
  printf '%s uploaded %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"
}

upload "daily/$stamp.dump.cms"
case "$stamp" in
  ??????01T*) upload "monthly/$stamp.dump.cms" ;;
esac
