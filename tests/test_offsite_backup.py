"""Off-host backups: settings, encryption, upload and the nightly crontab entry.

Docker, curl and crontab are fakes on PATH; openssl is real, so the encrypted
object is proved to decrypt back to the dump with the private key only.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHA = "47f3fd9e56b560eba2804b99db348d883f1abdf3"
DUMP = "PGDMP fake dump\n"

sys.path.insert(0, str(ROOT / "scripts"))
import render_cloud_env  # noqa: E402

BACKUP_ENV = {
    "R2_ENDPOINT": "https://account.r2.cloudflarestorage.com",
    "R2_BUCKET": "stock-backups",
    "R2_ACCESS_KEY_ID": "keyid",
    "R2_SECRET_ACCESS_KEY": "topsecret",
    "BACKUP_CERT_B64": "Y2VydA==",
}
PING = "https://hc-ping.com/0b5c7f0e-1111-2222-3333-444455556666"


def _render(**extra) -> str:
    return render_cloud_env.render({
        "DEPLOY_SHA": SHA, "IMAGE_REPOSITORY": "ghcr.io/o/r",
        "POSTGRES_PASSWORD": "0f" * 32, "SITE_ADDRESS": "example.com", **extra})


def test_backup_settings_are_optional_but_all_or_nothing():
    assert "R2_" not in _render()
    text = _render(**BACKUP_ENV)
    for name, value in BACKUP_ENV.items():
        assert f"{name}='{value}'" in text
    for name in BACKUP_ENV:
        with pytest.raises(render_cloud_env.EnvError, match=name):
            _render(**{**BACKUP_ENV, name: ""})
    with pytest.raises(render_cloud_env.EnvError, match="R2_ENDPOINT"):
        _render(**{**BACKUP_ENV, "R2_ENDPOINT": "http://insecure.example"})


def test_ping_url_is_optional_and_checked():
    assert "BACKUP_PING_URL" not in _render(**BACKUP_ENV)
    assert f"BACKUP_PING_URL='{PING}'" in _render(**BACKUP_ENV, BACKUP_PING_URL=PING)
    for bad in ("http://hc-ping.com/x", PING + "/", PING + '"\nurl = "x'):
        with pytest.raises(render_cloud_env.EnvError, match="BACKUP_PING_URL"):
            _render(**BACKUP_ENV, BACKUP_PING_URL=bad)


def _host(tmp_path: Path, env: dict[str, str], day: str = "20261215",
          dump_status: int = 0) -> tuple[Path, dict[str, str]]:
    host, fake = tmp_path / "app", tmp_path / "bin"
    (host / "scripts").mkdir(parents=True)
    fake.mkdir()
    for name in ("backup_offsite.sh", "deploy_remote.sh", "healthcheck.sh"):
        shutil.copy(ROOT / "scripts" / name, host / "scripts" / name)
        (host / "scripts" / name).chmod(0o755)
    (host / ".env").write_text(
        "COMPOSE_FILE='compose.yaml:compose.cloud.yaml'\n"
        f"APP_IMAGE='ghcr.io/o/r:{SHA}'\n"
        + "".join(f"{k}='{v}'\n" for k, v in env.items()))
    fakes = {
        "docker": (f"case \"$*\" in\n  *pg_dump*) printf 'PGDMP fake dump\\n'; exit {dump_status} ;;\n"
                   f"  *printenv*) echo {SHA} ;;\nesac\n"),
        # Keeps the arguments, stdin (the credentials) and the uploaded file.
        "curl": (f"echo \"$*\" >> '{tmp_path}/curl.args'\n"
                 f"case \"$*\" in *--config*) cat >> '{tmp_path}/curl.stdin' ;; esac\n"
                 "while [ $# -gt 0 ]; do\n"
                 f"  [ \"$1\" = --upload-file ] && cp \"$2\" '{tmp_path}/uploaded'\n"
                 "  shift\ndone\nexit 0\n"),
        "crontab": (f"if [ \"$1\" = -l ]; then cat '{tmp_path}/crontab' 2>/dev/null; "
                    f"else cat > '{tmp_path}/crontab.new' && "
                    f"mv '{tmp_path}/crontab.new' '{tmp_path}/crontab'; fi\n"),
        "date": f"echo {day}T023000Z\n",
    }
    for name, body in fakes.items():
        (fake / name).write_text("#!/bin/sh\n" + body)
        (fake / name).chmod(0o755)
    return host, {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"}


def _sh(host: Path, script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", f"scripts/{script}"], cwd=host, env=env,
                          capture_output=True, text=True)


@pytest.fixture(scope="module")
def keypair(tmp_path_factory) -> tuple[Path, str]:
    folder = tmp_path_factory.mktemp("keys")
    key, cert = folder / "key.pem", folder / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(key), "-out", str(cert), "-days", "30",
                    "-subj", "/CN=test"], check=True, capture_output=True)
    return key, base64.b64encode(cert.read_bytes()).decode()


@pytest.mark.parametrize("day,folders", [("20261215", ["daily"]),
                                         ("20270101", ["daily", "monthly"])])
def test_upload_is_encrypted_and_decrypts_with_the_private_key(tmp_path, keypair, day, folders):
    key, cert = keypair
    host, env = _host(tmp_path, {**BACKUP_ENV, "BACKUP_CERT_B64": cert}, day)
    result = _sh(host, "backup_offsite.sh", env)
    assert result.returncode == 0, result.stderr

    args = (tmp_path / "curl.args").read_text()
    urls = [line.split()[-1] for line in args.splitlines()]
    assert urls == [f"https://account.r2.cloudflarestorage.com/stock-backups/{f}/"
                    f"{day}T023000Z.dump.cms" for f in folders]
    assert "topsecret" not in args                       # never in the process list
    assert "keyid:topsecret" in (tmp_path / "curl.stdin").read_text()

    uploaded = tmp_path / "uploaded"
    assert DUMP.strip().encode() not in uploaded.read_bytes()
    clear = subprocess.run(["openssl", "cms", "-decrypt", "-binary", "-inform", "DER",
                            "-in", str(uploaded), "-inkey", str(key)],
                           check=True, capture_output=True)
    assert clear.stdout == DUMP.encode()


def test_a_failed_dump_uploads_nothing(tmp_path, keypair):
    host, env = _host(tmp_path, {**BACKUP_ENV, "BACKUP_CERT_B64": keypair[1]}, dump_status=1)
    assert _sh(host, "backup_offsite.sh", env).returncode != 0
    assert not (tmp_path / "curl.args").exists()


def test_unconfigured_host_refuses_to_back_up(tmp_path):
    host, env = _host(tmp_path, {})
    result = _sh(host, "backup_offsite.sh", env)
    assert result.returncode == 2 and "not configured" in result.stderr


@pytest.mark.parametrize("dump_status", [0, 1])
def test_every_run_reports_its_status_to_the_monitor(tmp_path, keypair, dump_status):
    host, env = _host(tmp_path, {**BACKUP_ENV, "BACKUP_CERT_B64": keypair[1],
                                 "BACKUP_PING_URL": PING}, dump_status=dump_status)
    result = _sh(host, "backup_offsite.sh", env)
    assert result.returncode == dump_status, result.stderr
    assert (tmp_path / "curl.stdin").read_text().splitlines()[-1] == f'url = "{PING}/{dump_status}"'
    assert PING not in (tmp_path / "curl.args").read_text()   # never in the process list


def test_an_unreachable_monitor_does_not_fail_the_backup(tmp_path, keypair):
    host, env = _host(tmp_path, {**BACKUP_ENV, "BACKUP_CERT_B64": keypair[1],
                                 "BACKUP_PING_URL": PING})
    (tmp_path / "bin" / "curl").write_text(
        "#!/bin/sh\ncat > /dev/null\ncase \"$*\" in *--upload-file*) ;; *) exit 22 ;; esac\n")
    result = _sh(host, "backup_offsite.sh", env)
    assert result.returncode == 0 and "Could not report" in result.stderr


def test_deploy_installs_one_crontab_entry_and_keeps_the_others(tmp_path):
    host, env = _host(tmp_path, BACKUP_ENV)
    crontab = tmp_path / "crontab"
    crontab.write_text("0 5 * * * other-job\n")
    for _ in range(2):
        result = _sh(host, "deploy_remote.sh", {**env, "EXPECTED_VERSION": SHA})
        assert result.returncode == 0, result.stderr
    lines = crontab.read_text().splitlines()
    assert lines[0] == "0 5 * * * other-job" and len(lines) == 2
    assert lines[1].startswith("30 2 * * * cd ") and "scripts/backup_offsite.sh" in lines[1]


def test_deploy_without_backup_settings_leaves_the_crontab_alone(tmp_path):
    host, env = _host(tmp_path, {})
    result = _sh(host, "deploy_remote.sh", {**env, "EXPECTED_VERSION": SHA})
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "crontab").exists()


def test_deploy_workflow_ships_the_script_and_settings():
    text = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert "scripts/backup_offsite.sh" in text
    for name in ("R2_SECRET_ACCESS_KEY", "R2_ACCESS_KEY_ID", "BACKUP_PING_URL"):
        assert f"{name}: ${{{{ secrets.{name} }}}}" in text
    for name in ("R2_ENDPOINT", "R2_BUCKET", "BACKUP_CERT_B64"):
        assert f"{name}: ${{{{ vars.{name} }}}}" in text
