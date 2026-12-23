---
name: nuc-ops
description: How the app is deployed and operated — on the NUC (Docker Compose services, read-only containers, update/rollback/backup/healthcheck scripts, Tailscale) and on the public cloud hosts (prod + staging behind Caddy, arm64 GHCR image by SHA, OpenTofu on Oracle Always Free, deploy workflow) — plus the infra roadmap status. Use for any deployment, Docker, CI/CD, staging, cloud, OpenTofu, backup, monitoring or "run it on the NUC" task.
---

# nuc-ops — deployment facts and roadmap

## Topology (`compose.yaml`)

| Service | Image | Notes |
|---|---|---|
| `db` | `postgres:16.9-bookworm` | volume `postgres_data`; network `database` (internal); **no published port** |
| `app` | `stock-graph-analyzer:local` (built from `Dockerfile`, `APP_VERSION` build arg) | Streamlit on **`127.0.0.1:8501` only**; entrypoint runs `alembic upgrade head` then streamlit; `read_only: true`, tmpfs `/tmp` (128 MB, noexec) and `~/.streamlit`; `./legacy:/legacy:ro`; `cap_drop: ALL`; healthcheck `/_stcore/health` |
| `radar-worker` | same image | `python -m stockanalyzer.radar_worker`; heartbeat `/tmp/radar-worker-heartbeat`; healthcheck `--healthcheck`; only writer of radar results |

- Exposure: host-level `sudo tailscale serve --bg http://127.0.0.1:8501` (HTTPS on
  443 of the tailnet name). No router forwarding, no Funnel.
- `.env` (from `.env.example`): `DATABASE_URL`, `POSTGRES_*` (hex password),
  `APP_ENV=production`, `AUTH_*`, `FINNHUB_KEY`, `TWELVEDATA_KEY`. Never commit it.
- Production requires a PostgreSQL `DATABASE_URL` (`Settings.from_env`);
  `DEV_AUTO_LOGIN` is ignored outside development + SQLite.
- Repo on the NUC: `/home/shambik/stock-graph-analyzer`. Users:
  `docker compose exec app python -m scripts.create_admin|create_user --username X`.
- Post-mortem on the NUC: `docker compose exec app python algolab/analyze.py --user <name>`.

## Scripts (`scripts/`, POSIX sh, `set -eu`)

- `update.sh`: refuses a dirty tree or detached HEAD → writes `.last-deploy` →
  `backup_db.sh` → `git pull --ff-only` → `APP_VERSION=$(git rev-parse HEAD)` →
  `docker compose build --pull app` → `up -d` → `healthcheck.sh`. (**Builds on the NUC** — roadmap step 2 replaces this with a pull.)
- `rollback.sh`: needs `ROLLBACK_CONFIRM=stockanalyzer`; backup, `git switch --detach <ref|.last-deploy>`, rebuild, healthcheck; DB not downgraded.
- `backup_db.sh`: `pg_dump --format=custom` → `${BACKUP_DIR:-./backups}/stockanalyzer-<UTC>.dump`, mode 600 (on the NUC only — no off-site copy yet). `restore_db.sh` keeps the app stopped on failure.
- `healthcheck.sh`: `pg_isready`, app health URL, worker `--healthcheck`, then
  host HEAD == app `APP_VERSION` == worker `APP_VERSION` (full 40-char SHAs).
- `deploy_nuc.sh`: first install (generates password, builds, creates admin, Tailscale Serve).
- Tests pin parts of these files (`tests/test_deployment_database.py`: compose
  private DB/loopback port, worker service, restore failure handling, entrypoint
  order). Update the tests with the scripts.

## Known constraints

- Containers are **read-only**: anything that writes outside a `tmpfs` mount fails in
  production. The app container mounts `/tmp`, `~/.streamlit` and `/app/.replay`
  (replay practice books and the scan cache; in memory, so they are lost on a
  restart). A new writable path needs its own `tmpfs` entry in `compose.yaml`.
- The container port is always `8501` (`Dockerfile`, `docker/entrypoint.sh`); only
  the host side is configurable: `APP_PORT` in `compose.yaml` and `healthcheck.sh`.
- Claude cloud sessions cannot reach the NUC; NUC work happens through Remote
  Control on the NUC (separate clone, never the production directory) or by
  giving the user exact commands.

## Cloud hosts (prod + staging) — see `docs/cloud-deployment.md`

- `compose.cloud.yaml` overlay (selected by `COMPOSE_FILE` in the host `.env`): Caddy
  is the only service publishing ports (80/443), `deploy/caddy/Caddyfile` proxies
  `app:8501`; `CADDY_AUTH=basic` adds a password prompt (not set by the deploy workflow: staging and production rely on the app's own sign-in).
- `.github/workflows/image.yml` (called by `deploy.yml`): arm64 build → one tag per commit,
  `ghcr.io/michael-ga/stock-graph-analyzer:<full sha>` (never `latest`).
- `.github/workflows/deploy.yml`: GitHub environments `staging` (push to
  `devel`) and `production` (push to `main`, approval). SSH as `deploy`
  with a pinned host key, `.env` rendered by `scripts/render_cloud_env.py` (single-
  quoted values, hex `POSTGRES_PASSWORD`), then `scripts/deploy_remote.sh` (backup →
  pull → `up --no-build --wait` → `healthcheck.sh` with `EXPECTED_VERSION`).
- `infra/` (OpenTofu 1.13, provider `oracle/oci` ~> 9.14): only `modules/oci-*` are
  Oracle-specific; `infra/cloud-init/app-host.yaml.tftpl` is provider-neutral (data
  volume at `/srv/stock` = Docker data root). `.github/workflows/infra.yml`: fmt/validate
  on PRs, plan/apply on dispatch in the `infra` environment. A variable validation
  refuses plans above the Always Free allowance (2026: 2 OCPU / 12 GB / 200 GB).
- Hosts are public (no Tailscale/Cloudflare yet); SSH is open but key-only.

## Roadmap (agreed plan) — status

1. ✅ Migration SQLite → repositories + GitHub Actions CI (PRs #22/#23, merged into `feat/main-safe-merge`).
2. 🟡 Image on GHCR by full SHA (`image.yml`) and cloud deploys by pull — done for the cloud hosts; the NUC's `update.sh` still builds locally.
3. 🟡 Staging: moved to its own cloud host (Oracle) instead of the NUC; code in place, hosts not created yet.
4. ⬜ **Off-host backups with restic** (encrypted, retention policy, restore drill) + **healthchecks.io** ping from the radar worker heartbeat (alert on missed pings).
