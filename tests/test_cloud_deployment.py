"""Cloud deployment: compose overlay, Caddy, .env rendering, deploy scripts, workflows.

The cloud hosts run the CI-built image behind Caddy (compose.cloud.yaml); the NUC
keeps building locally with compose.yaml alone. These tests pin the security
properties of that split and the deploy flow, without Docker or a network.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SHA = "47f3fd9e56b560eba2804b99db348d883f1abdf3"
OTHER_SHA = "b" * 40

sys.path.insert(0, str(ROOT / "scripts"))
import render_cloud_env  # noqa: E402


def _yaml(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text())


# --------------------------------------------------------------------------- #
# Compose
# --------------------------------------------------------------------------- #
def test_nuc_compose_still_builds_the_local_image_by_default():
    compose = _yaml("compose.yaml")
    app, worker = compose["services"]["app"], compose["services"]["radar-worker"]
    assert app["image"] == "${APP_IMAGE:-stock-graph-analyzer:local}"
    assert worker["image"] == app["image"]
    assert "build" in app


def test_library_caches_go_to_a_writable_mount():
    for name in ("app", "radar-worker"):
        service = _yaml("compose.yaml")["services"][name]
        assert service["read_only"] is True
        assert service["environment"]["XDG_CACHE_HOME"].startswith("/tmp/")
        assert any(mount.startswith("/tmp:rw") for mount in service["tmpfs"])


def test_cloud_overlay_publishes_only_caddy():
    overlay = _yaml("compose.cloud.yaml")
    services = overlay["services"]
    published = {name for name, svc in services.items() if svc.get("ports")}
    assert published == {"caddy"}
    assert services["caddy"]["ports"] == ["80:80", "443:443", "443:443/udp"]
    # The database never joins the public-facing network.
    assert set(services) == {"caddy", "app"}
    assert services["app"]["networks"] == ["web"]
    assert services["caddy"]["networks"] == ["web"]
    assert "internal" not in overlay["networks"]["web"]


def test_caddy_runs_hardened_on_a_pinned_image():
    caddy = _yaml("compose.cloud.yaml")["services"]["caddy"]
    image = caddy["image"]
    assert image.startswith("caddy:") and image.split(":", 1)[1][0].isdigit()
    assert caddy["read_only"] is True
    assert caddy["cap_drop"] == ["ALL"]
    assert caddy["cap_add"] == ["NET_BIND_SERVICE"]
    assert "no-new-privileges:true" in caddy["security_opt"]
    assert caddy["environment"]["SITE_ADDRESS"].startswith("${SITE_ADDRESS:?")
    assert "./deploy/caddy:/etc/caddy:ro" in caddy["volumes"]


def test_caddyfile_proxies_streamlit_and_selects_the_auth_snippet():
    caddyfile = (ROOT / "deploy/caddy/Caddyfile").read_text()
    assert "{$SITE_ADDRESS} {" in caddyfile
    assert "reverse_proxy app:8501" in caddyfile
    assert "import auth/{$CADDY_AUTH:none}.caddy" in caddyfile
    assert "admin off" in caddyfile
    assert "basic_auth" in (ROOT / "deploy/caddy/auth/basic.caddy").read_text()
    assert "basic_auth" not in (ROOT / "deploy/caddy/auth/none.caddy").read_text()


@pytest.mark.skipif(shutil.which("caddy") is None, reason="caddy binary not installed")
@pytest.mark.parametrize("auth", ["none", "basic"])
def test_caddyfile_adapts(auth):
    env = {**os.environ, "SITE_ADDRESS": "203-0-113-7.sslip.io", "CADDY_AUTH": auth,
           "BASIC_AUTH_USER": "team", "BASIC_AUTH_HASH": "$2a$14$" + "x" * 53}
    result = subprocess.run(
        ["caddy", "adapt", "--config", "deploy/caddy/Caddyfile", "--adapter", "caddyfile"],
        cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert ("authentication" in result.stdout) is (auth == "basic")


def test_image_and_deploy_files_stay_out_of_the_app_image():
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert "infra" in ignored and "deploy" in ignored


# --------------------------------------------------------------------------- #
# .env rendering
# --------------------------------------------------------------------------- #
def _env(**overrides) -> dict[str, str]:
    base = {
        "DEPLOY_SHA": SHA,
        "IMAGE_REPOSITORY": "ghcr.io/michael-ga/stock-graph-analyzer",
        "POSTGRES_PASSWORD": "0f" * 32,
        "SITE_ADDRESS": "203-0-113-7.sslip.io",
        "FINNHUB_KEY": "fin$key",
    }
    base.update(overrides)
    return base


def _parse(text: str) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in text.splitlines()
             if line and not line.startswith("#"))
    return {key: value for key, value in pairs}


def test_rendered_env_pins_the_image_and_quotes_every_value():
    values = _parse(render_cloud_env.render(_env()))
    assert values["APP_IMAGE"] == f"'ghcr.io/michael-ga/stock-graph-analyzer:{SHA}'"
    assert values["COMPOSE_FILE"] == "'compose.yaml:compose.cloud.yaml'"
    assert values["DATABASE_URL"] == (
        f"'postgresql+psycopg://stockapp:{'0f' * 32}@db:5432/stockanalyzer'")
    assert values["CADDY_AUTH"] == "'none'"
    # Single quotes: Compose reads "$" literally, so keys and hashes survive.
    assert values["FINNHUB_KEY"] == "'fin$key'"
    assert all(v.startswith("'") and v.endswith("'") for v in values.values())
    assert "TWELVEDATA_KEY" not in values and "BASIC_AUTH_HASH" not in values


def test_rendered_env_basic_auth_requires_a_bcrypt_hash():
    digest = "$2a$14$" + "x" * 53
    values = _parse(render_cloud_env.render(
        _env(CADDY_AUTH="basic", BASIC_AUTH_USER="team", BASIC_AUTH_HASH=digest)))
    assert values["BASIC_AUTH_HASH"] == f"'{digest}'"
    with pytest.raises(render_cloud_env.EnvError, match="bcrypt"):
        render_cloud_env.render(_env(CADDY_AUTH="basic", BASIC_AUTH_USER="team",
                                     BASIC_AUTH_HASH="plaintext"))


@pytest.mark.parametrize("override,message", [
    ({"DEPLOY_SHA": "abc123"}, "DEPLOY_SHA"),
    ({"POSTGRES_PASSWORD": "short"}, "POSTGRES_PASSWORD"),
    ({"POSTGRES_PASSWORD": "p@ss/word-with-url-specials-0123456789"}, "POSTGRES_PASSWORD"),
    ({"SITE_ADDRESS": "https://example.com/"}, "SITE_ADDRESS"),
    ({"IMAGE_REPOSITORY": "GHCR.io/Owner/Name"}, "IMAGE_REPOSITORY"),
    ({"CADDY_AUTH": "digest"}, "CADDY_AUTH"),
    ({"FINNHUB_KEY": "it's"}, "FINNHUB_KEY"),
    ({"TWELVEDATA_KEY": "a\nb"}, "TWELVEDATA_KEY"),
])
def test_rendered_env_refuses_values_compose_cannot_carry(override, message):
    with pytest.raises(render_cloud_env.EnvError, match=message):
        render_cloud_env.render(_env(**override))


def test_render_cli_writes_a_private_file(tmp_path):
    out = tmp_path / "host.env"
    result = subprocess.run([sys.executable, str(ROOT / "scripts/render_cloud_env.py"), str(out)],
                            env={**os.environ, **_env()}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    bad = subprocess.run([sys.executable, str(ROOT / "scripts/render_cloud_env.py"), str(out)],
                         env={**os.environ, **_env(DEPLOY_SHA="nope")},
                         capture_output=True, text=True)
    assert bad.returncode == 1 and "DEPLOY_SHA" in bad.stderr


# --------------------------------------------------------------------------- #
# Host scripts (fake docker/curl/git on PATH; nothing real runs)
# --------------------------------------------------------------------------- #
def _fake_bin(tmp_path: Path, app_version: str, worker_version: str) -> Path:
    log = tmp_path / "calls.log"
    fake = tmp_path / "bin"
    fake.mkdir()
    script = fake / "fake-command"
    script.write_text(
        "#!/bin/sh\n"
        f"echo \"$(basename \"$0\") $*\" >> '{log}'\n"
        "case \"$(basename \"$0\"):$*\" in\n"
        f"  git:*) printf '%s\\n' '{SHA}' ;;\n"
        f"  docker:*exec*-T*app*printenv*APP_VERSION*) printf '%s\\n' '{app_version}' ;;\n"
        f"  docker:*exec*-T*radar-worker*printenv*APP_VERSION*) printf '%s\\n' '{worker_version}' ;;\n"
        "  *) exit 0 ;;\n"
        "esac\n")
    script.chmod(0o755)
    for name in ("git", "docker", "curl"):
        os.link(script, fake / name)
    return fake


def _host_dir(tmp_path: Path, image_tag: str) -> Path:
    host = tmp_path / "app"
    (host / "scripts").mkdir(parents=True)
    for name in ("deploy_remote.sh", "healthcheck.sh", "backup_db.sh"):
        shutil.copy(ROOT / "scripts" / name, host / "scripts" / name)
    (host / ".env").write_text(
        "COMPOSE_FILE='compose.yaml:compose.cloud.yaml'\n"
        f"APP_IMAGE='ghcr.io/michael-ga/stock-graph-analyzer:{image_tag}'\n")
    return host


def _run(script: Path, fake: Path, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(script)], cwd=script.parent.parent,
                          env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", **env},
                          capture_output=True, text=True)


def test_healthcheck_accepts_the_expected_version_without_git(tmp_path):
    fake = _fake_bin(tmp_path, SHA, SHA)
    result = _run(ROOT / "scripts/healthcheck.sh", fake, EXPECTED_VERSION=SHA)
    assert result.returncode == 0, result.stderr
    assert f"Expected APP_VERSION: {SHA}" in result.stdout
    assert "git rev-parse" not in (tmp_path / "calls.log").read_text()


def test_healthcheck_rejects_a_container_on_another_build(tmp_path):
    fake = _fake_bin(tmp_path, SHA, OTHER_SHA)
    result = _run(ROOT / "scripts/healthcheck.sh", fake, EXPECTED_VERSION=SHA)
    assert result.returncode != 0
    assert "mismatch" in result.stderr


def test_deploy_refuses_an_image_not_tagged_with_the_expected_sha(tmp_path):
    fake = _fake_bin(tmp_path, SHA, SHA)
    host = _host_dir(tmp_path, OTHER_SHA)
    result = _run(host / "scripts/deploy_remote.sh", fake, EXPECTED_VERSION=SHA)
    assert result.returncode == 2
    assert "is not tagged" in result.stderr
    assert not (tmp_path / "calls.log").exists()        # docker never called


def test_deploy_pulls_recreates_without_building_waits_then_verifies(tmp_path):
    fake = _fake_bin(tmp_path, SHA, SHA)
    host = _host_dir(tmp_path, SHA)
    result = _run(host / "scripts/deploy_remote.sh", fake, EXPECTED_VERSION=SHA)
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()
    pull = calls.index("docker compose pull --quiet")
    up = calls.index("docker compose up -d --no-build --remove-orphans --wait --wait-timeout 300")
    verify = next(i for i, c in enumerate(calls) if "printenv APP_VERSION" in c)
    assert pull < up < verify
    assert f"Deployed {SHA}" in result.stdout


def test_deploy_requires_the_cloud_compose_files(tmp_path):
    fake = _fake_bin(tmp_path, SHA, SHA)
    host = _host_dir(tmp_path, SHA)
    (host / ".env").write_text(f"APP_IMAGE='ghcr.io/x/y:{SHA}'\n")
    result = _run(host / "scripts/deploy_remote.sh", fake, EXPECTED_VERSION=SHA)
    assert result.returncode == 2 and "COMPOSE_FILE" in result.stderr


# --------------------------------------------------------------------------- #
# Workflows
# --------------------------------------------------------------------------- #
def _workflow(name: str) -> dict:
    data = _yaml(f".github/workflows/{name}")
    data["on"] = data.pop(True, data.get("on"))   # YAML 1.1 reads `on:` as True
    return data


def test_image_workflow_builds_arm64_and_tags_only_the_sha():
    build = _workflow("image.yml")["jobs"]["build"]
    assert build["runs-on"] == "ubuntu-24.04-arm"
    step = next(s for s in build["steps"] if "build-push-action" in s.get("uses", ""))["with"]
    assert step["platforms"] == "linux/arm64"
    assert step["tags"] == "${{ env.IMAGE }}:${{ github.sha }}"
    assert step["push"] == "${{ github.event_name != 'pull_request' }}"
    assert step["build-args"] == "APP_VERSION=${{ github.sha }}"


def test_deploy_workflow_maps_devel_to_staging_and_main_to_production():
    workflow = _workflow("deploy.yml")
    assert workflow["on"]["push"]["branches"] == ["devel", "main"]
    job = workflow["jobs"]["deploy"]
    target = "inputs.environment || (github.ref_name == 'main' && 'production' || 'staging')"
    assert job["environment"]["name"] == "${{ " + target + " }}"
    assert job["concurrency"]["group"] == "deploy-${{ " + target + " }}"
    assert job["needs"] == ["tests", "image"]
    assert "needs.tests.result == 'success' && needs.image.result == 'success'" in job["if"]
    assert "workflow_call" in _workflow("ci.yml")["on"]
    text = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert "StrictHostKeyChecking yes" in text
    assert "ref: ${{ env.DEPLOY_SHA }}" in text          # files from the image's commit
    assert "docker logout ghcr.io" in text
    check = next(s for s in job["steps"] if s.get("name") == "Check the commit is on main")
    assert "inputs.environment == 'production'" in check["if"]
    assert "compare/main...$DEPLOY_SHA" in check["run"]


@pytest.mark.parametrize("base, head, allowed", [
    ("main", "o/r:devel", True),
    ("main", "o/r:feature", False),
    ("main", "fork/r:devel", False),
    ("devel", "o/r:feature", True),
])
def test_main_only_takes_pull_requests_from_devel(base, head, allowed):
    workflow = _workflow("main-source.yml")
    assert "edited" in workflow["on"]["pull_request"]["types"]   # base branch changed
    script = workflow["jobs"]["check"]["steps"][0]["run"]
    result = subprocess.run(["bash", "-c", script], capture_output=True,
                            env={"BASE": base, "HEAD": head, "GITHUB_REPOSITORY": "o/r"})
    assert (result.returncode == 0) is allowed


def test_deploy_workflow_never_switches_on_the_caddy_prompt():
    """Staging and production rely on the app's own sign-in: the workflow passes no
    CADDY_AUTH / BASIC_AUTH_*, so the rendered .env always says "none"."""
    workflow = (ROOT / ".github/workflows/deploy.yml").read_text()
    for name in ("CADDY_AUTH", "BASIC_AUTH_USER", "BASIC_AUTH_HASH"):
        assert f"{name}:" not in workflow
    assert _parse(render_cloud_env.render(_env()))["CADDY_AUTH"].strip("'") == "none"


def test_caddy_lets_browsers_keep_the_app_fonts():
    caddyfile = (ROOT / "deploy/caddy/Caddyfile").read_text()
    assert "@app_static path /app/static/*" in caddyfile
    assert 'header @app_static >Cache-Control "public, max-age=604800"' in caddyfile
