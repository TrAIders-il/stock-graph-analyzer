# Cloud deployment (production + staging)

Two public hosts, `prod` and `staging`, run the same CI-built image behind Caddy
(automatic HTTPS). Today they are Oracle Cloud Always Free Ampere (arm64) VMs; the
design keeps the provider swappable. The NUC deployment
([`nuc-deployment.md`](nuc-deployment.md)) is unchanged and independent.

```
GitHub push ──► Image workflow ──► ghcr.io/<owner>/<repo>:<sha>  (arm64)
                                         │
                Deploy workflow ── SSH ──┴──► host: compose pull/up, health check
                                               ├─ caddy  :80/:443 (only public ports)
                                               ├─ app    127.0.0.1:8501 (Streamlit)
                                               ├─ radar-worker
                                               └─ db     internal network only
Infra workflow (OpenTofu) ──► network, VMs, data volumes
```

## Layers and what is provider-specific

| Layer | Files | Provider-specific? |
|---|---|---|
| Infrastructure | `infra/tofu/modules/oci-network`, `infra/tofu/modules/oci-host`, `infra/tofu/envs/oci` | **Yes** (Oracle) |
| Host bootstrap | `infra/cloud-init/app-host.yaml.tftpl` | No (Ubuntu 24.04 + a data volume) |
| Runtime | `compose.yaml` + `compose.cloud.yaml`, `deploy/caddy/` | No |
| Delivery | `.github/workflows/image.yml`, `deploy.yml`, `scripts/deploy_remote.sh`, `scripts/render_cloud_env.py` | No |

**Changing provider** means writing `modules/<provider>-network` and
`modules/<provider>-host` (a VM with a data volume, the cloud-init document as user
data, an output `public_ip`) and an `envs/<provider>` root, then: apply, restore the
latest database dump on the new host, update the GitHub environments' `DEPLOY_HOST`,
`DEPLOY_SSH_KNOWN_HOSTS` and `SITE_ADDRESS`, and deploy. Nothing else changes.

## Oracle Always Free (checked 2026-12)

- Ampere A1: **1,500 OCPU-hours and 9,000 GB-hours per month = 2 OCPUs + 12 GB**
  (halved in 2026 from 4 OCPUs / 24 GB). Block storage: 200 GB total (boot volumes
  included). Object Storage: 20 GB. Egress: 10 TB/month.
- Always Free compute exists only in the tenancy's **home region**, chosen at sign-up
  and permanent. Regions with 3 availability domains (e.g. Frankfurt) give more room
  on "Out of host capacity"; set `availability_domain_number` to retry elsewhere.
- Oracle may reclaim Always Free instances that are idle for 7 days (95th-percentile
  CPU, network and, on A1, memory all under 20%). A Pay As You Go account keeps the
  Always Free allowance at no cost; add a small budget alert.
- Defaults (`infra/tofu/envs/oci/variables.tf`): `prod` 1 OCPU / 8 GB, `staging`
  1 OCPU / 4 GB, each with a 50 GB boot and a 50 GB data volume: exactly the
  allowance. A variable validation fails any plan that exceeds `free_tier_limits`.

## One-time setup

### 1. Oracle console

1. Compartment `stock-analyzer`.
2. Group and user `tofu-ci` (no console password); policy in the root compartment:
   ```
   Allow group 'Default'/'tofu-ci' to manage all-resources in compartment stock-analyzer
   Allow group 'Default'/'tofu-ci' to inspect compartments in tenancy
   ```
3. API key for `tofu-ci` (keep the private key out of the repository).
4. Private bucket `tofu-state` (versioning on) in the compartment; note the Object
   Storage namespace.
5. A customer secret key for `tofu-ci` (S3-compatible access to the state bucket).
6. A budget alert (e.g. 1 USD).

### 2. SSH keys

- **Admin key(s)**: your own public key(s), for `ssh ubuntu@<ip>`.
- **Deploy key**: a dedicated pair for GitHub Actions:
  `ssh-keygen -t ed25519 -N '' -C github-actions-deploy -f deploy_key`. The public
  half goes to `DEPLOY_SSH_PUBLIC_KEYS`, the private half to the `DEPLOY_SSH_KEY`
  secret of each app environment.

### 3. GitHub (repository admin)

Create three environments under *Settings → Environments*:

| Environment | Variables | Secrets |
|---|---|---|
| `infra` (required reviewers) | `OCI_TENANCY_OCID`, `OCI_USER_OCID`, `OCI_FINGERPRINT`, `OCI_REGION`, `OCI_COMPARTMENT_OCID`, `OCI_OBJECT_STORAGE_NAMESPACE`, `TOFU_STATE_ACCESS_KEY_ID`, optional `TOFU_STATE_BUCKET`, `ADMIN_SSH_PUBLIC_KEYS` and `DEPLOY_SSH_PUBLIC_KEYS` (JSON lists) | `OCI_PRIVATE_KEY`, `TOFU_STATE_SECRET_KEY` |
| `staging` | `DEPLOY_HOST`, `DEPLOY_SSH_KNOWN_HOSTS`, `SITE_ADDRESS`; optional `DEPLOY_USER`, `APP_DIR`, `AUTH_*` | `DEPLOY_SSH_KEY`, `POSTGRES_PASSWORD`, optional `FINNHUB_KEY`, `TWELVEDATA_KEY` |
| `production` (required reviewers) | same as staging | same as staging (its own `POSTGRES_PASSWORD`) |

- `POSTGRES_PASSWORD`: hex only, `openssl rand -hex 32` (it is embedded in
  `DATABASE_URL`).
- `DEPLOY_SSH_KNOWN_HOSTS`: `ssh-keyscan -t ed25519 <ip>`, checked against the
  host key shown in the instance's console output before you trust it.
- `SITE_ADDRESS`: the `site_address` output (`<ip-with-dashes>.sslip.io`, a free
  name that resolves to the IP and gets a Let's Encrypt certificate) or your own
  domain pointing at the IP.

Secrets never leave GitHub except into each host's `.env` (mode 0600, rewritten on
every deploy by `scripts/render_cloud_env.py`).

### 4. Create the hosts

*Actions → Infra → Run workflow → `plan`*, review, then `apply`. The job prints the
hosts' IPs and `site_address` values. Cloud-init takes a few minutes: it formats and
mounts the data volume at `/srv/stock` (Docker's data root, so the database lives
there), installs Docker, creates the `deploy` user, hardens SSH and opens 80/443.

Instance changes to the image or cloud-init are ignored on existing hosts; rebuild
one deliberately with `tofu apply -replace='module.host["staging"].oci_core_instance.this'`
(the data volume, and so the database, survives). Data volumes carry
`prevent_destroy`.

### 5. First deploy and first user

1. Fill the `staging` environment, then *Actions → Deploy → Run workflow* with
   `staging` and a SHA that was already built (or merge to
   `devel`: staging deploys automatically).
2. Create the administrator on the host:
   `ssh ubuntu@<ip>`, then
   `cd /srv/stock/app && sudo -u deploy docker compose exec app python -m scripts.create_admin --username admin`.
3. Production: merge `devel` into `main`; the run waits for an approval (*Review
   deployments*). It can also be started by hand with *Run workflow → production*.

### 6. Branch and release rules

- Work branches start from `devel` and are merged into `devel` (green CI):
  tests + image → **staging**, automatically.
- `devel` is merged into `main` (green CI, one approval): tests + image →
  **production**, after an approval in GitHub. Use a merge commit, not squash or
  cherry-picks, so that the two branches keep the same history.
- `main` only takes pull requests from `devel` (required check *main only from
  devel*, `main-source.yml`).
- Production refuses a SHA that is not on `main`, and its environment only accepts
  runs from `main` (*Deployment branches and tags*).
- When several production runs wait, approve the newest and reject the others:
  approving an older one afterwards rolls production back.

## Deploys, rollbacks, operations

- **Deploy** = `scripts/deploy_remote.sh` on the host: refuses an image not tagged
  with the expected SHA, dumps the database (`backups/`, last 20 kept), pulls,
  recreates without building, waits for health, then `healthcheck.sh` checks that the
  app and worker run exactly that SHA. Migrations run in the app entrypoint.
- **Rollback** = run Deploy with an older SHA. The database is not downgraded; restore
  a dump with `scripts/restore_db.sh` if a migration must be undone.
- **Logs**: `cd /srv/stock/app && sudo -u deploy ./scripts/logs.sh`.
- **Moving data from the NUC**: `scripts/backup_db.sh` on the NUC, copy the dump to
  the host, `scripts/restore_db.sh` there (see [`backup-restore.md`](backup-restore.md)).

## Security notes

- Public ports: 80/443 (Caddy) and 22 (SSH: keys only, no root, fail2ban). SSH is
  open to the internet because GitHub-hosted runners deploy over it; narrow
  `ssh_ingress_cidrs` if deploys move to a self-hosted runner or a VPN.
- The app's own login (Argon2, lockout) is the only gate on staging and on
  production. The deploy workflow no longer passes `CADDY_AUTH`, so the Caddy
  basic-auth prompt (`deploy/caddy/auth/basic.caddy`) stays off; it remains
  available for a host configured by hand (`CADDY_AUTH=basic`, `BASIC_AUTH_USER`,
  `BASIC_AUTH_HASH` in its `.env`).
- The deploy user is in the `docker` group, which is root-equivalent on the host;
  its key exists only in the GitHub environments.
- Encrypted off-host backups: see [`backup-restore.md`](backup-restore.md).
- Not done yet: alerting, for uptime and for a nightly backup that fails.
