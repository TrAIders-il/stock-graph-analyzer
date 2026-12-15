# Backup and restore

Database dumps contain personal trading history and Argon2 password hashes. The
scripts create mode-`0600` custom-format dumps under `./backups` by default.

```bash
BACKUP_DIR=/opt/stock-analyzer/backups ./scripts/backup_db.sh
RESTORE_CONFIRM=stockanalyzer ./scripts/restore_db.sh /opt/stock-analyzer/backups/stockanalyzer-....dump
```

Restore is destructive to matching objects. The restore script requires an explicit
confirmation value, stops the app, restores with `--exit-on-error`, and cleans up the
temporary dump. It restarts the app only after a successful restore and only if the app
was running beforehand; failures leave the app stopped to avoid serving partial data.
Take a final dump and verify the selected file
before running it. Perform a quarterly drill into a fresh disposable Compose project
and compare counts for users, analyses, trades, paper trades, watchlists, and
swing-watch rows.

Run disposable-cache retention with:

```bash
docker compose exec app python -m scripts.prune_history --intraday-days 30
```

Analysis/trade history is never deleted unless `--history-days` is explicitly set.
Store at least one encrypted off-host copy. Never include `.env` in database backups.

## Nightly off-host backups (cloud hosts)

`scripts/backup_offsite.sh` runs every night at 02:30 UTC on each cloud host. It
dumps the database, encrypts it for a public certificate and uploads it to a private
Cloudflare R2 bucket as `daily/<stamp>.dump.cms`, and also as `monthly/...` on the
1st. The host cannot decrypt its own backups: the private key stays with the owner,
**and without it the backups are unreadable**.

Setup, once:

1. Create the key pair anywhere but on the hosts, with a passphrase. Keep
   `backup-key.pem` in two safe places (e.g. a password manager and a USB key).
   ```bash
   openssl req -x509 -newkey rsa:4096 -days 36500 -subj /CN=stock-backup \
     -keyout backup-key.pem -out backup-cert.pem
   base64 -w0 backup-cert.pem    # value of BACKUP_CERT_B64
   ```
2. In R2, for each environment: a private bucket; lifecycle rules deleting `daily/`
   after 30 days and `monthly/` after 365; bucket lock rules with slightly shorter
   periods (29 and 364 days), so that a compromised host cannot delete its backups;
   an API token with *Object Read & Write* on that bucket only.
3. In each GitHub environment: variables `R2_ENDPOINT`
   (`https://<account id>.r2.cloudflarestorage.com`), `R2_BUCKET` and
   `BACKUP_CERT_B64`; secrets `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`. Set all
   five or none. The next deploy installs the crontab entry.

Run one now and read the log:

```bash
sudo -u deploy sh /srv/stock/app/scripts/backup_offsite.sh
sudo tail /srv/stock/app/backups/offsite.log
```

### Alert when a backup fails or does not run

Create one check per environment on [Healthchecks.io](https://healthchecks.io) with
the cron schedule `30 2 * * *`, time zone UTC and a grace time of 1 hour. Save its
ping URL (`https://hc-ping.com/<uuid>`) as the secret `BACKUP_PING_URL` of the GitHub
environment, then deploy. Every run reports its exit status: the service sends an
e-mail at once after a failure, and after the grace time when nothing reported (host
down, crontab entry gone). Only the status is sent, never data.

Prove that the alert arrives by making one run fail, then run a normal one to clear it:

```bash
sudo -u deploy env POSTGRES_DB=missing sh /srv/stock/app/scripts/backup_offsite.sh
```

To restore, download the object from the R2 dashboard, decrypt it away from the
hosts with OpenSSL 3 or later (1.1.1 cannot read AES-GCM messages), then use
`restore_db.sh` as above:

```bash
openssl cms -decrypt -binary -inform DER -inkey backup-key.pem \
  -in <stamp>.dump.cms -out <stamp>.dump
```
