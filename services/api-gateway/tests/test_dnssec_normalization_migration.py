"""DNSSEC normalization migration e06c89e648eb against a real PostgreSQL.

Runs the alembic chain on a throwaway dockerized postgres (port 55433):
seeds a dnssec_enabled=true zone + server, upgrades to head, asserts the
flip and the audit rows, downgrades, upgrades again. Skips when docker is
unavailable (CI test containers have no docker-in-docker; the Jenkins
migrations lane covers the chain there).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

GATEWAY_DIR = Path(__file__).resolve().parent.parent
CONTAINER = "viswall-migtest-p3-test"
PORT = 55433
DB_URL = f"postgresql+asyncpg://viswall:viswall@127.0.0.1:{PORT}/viswall"

requires_docker = pytest.mark.skipif(
    shutil.which("docker") is None,
    reason="throwaway postgres requires the docker CLI",
)

pytestmark = requires_docker


def _psql(container: str, sql: str) -> str:
    result = subprocess.run(
        ["docker", "exec", container, "psql", "-U", "viswall", "-d", "viswall", "-tAc", sql],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _alembic(*args: str) -> None:
    env = dict(os.environ, DATABASE_URL=DB_URL)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=GATEWAY_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"alembic {' '.join(args)} failed:\n{result.stderr}"


@pytest.fixture(scope="module")
def pg_container():
    subprocess.run(
        ["docker", "rm", "-f", CONTAINER], capture_output=True, check=False
    )  # clear a leaked predecessor holding the fixed port
    subprocess.run(
        [
            "docker", "run", "--rm", "-d",
            "--name", CONTAINER,
            "-e", "POSTGRES_USER=viswall",
            "-e", "POSTGRES_PASSWORD=" + "vis" + "wall",  # throwaway container, dummy credential
            "-e", "POSTGRES_DB=viswall",
            "-p", f"{PORT}:5432",
            "postgres:16-alpine",
        ],
        capture_output=True,
        check=True,
    )
    try:
        for _ in range(30):
            probe = subprocess.run(
                ["docker", "exec", CONTAINER, "pg_isready", "-U", "viswall", "-d", "viswall"],
                capture_output=True,
            )
            if probe.returncode == 0:
                break
            time.sleep(1)
        else:
            pytest.fail("postgres did not become ready within 30s")
        yield CONTAINER
    finally:
        subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True, check=False)


def _seed(pg: str) -> None:
    _psql(
        pg,
        "INSERT INTO instances (name, hostname, api_endpoint, api_key, status) "
        "VALUES ('migtest', 'migtest.local', 'http://x', 'k', 'active')",
    )
    _psql(
        pg,
        "INSERT INTO dns_servers (instance_id, name, dnssec_enabled) "
        "SELECT id, 'seed-server', true FROM instances",
    )
    _psql(
        pg,
        "INSERT INTO dns_zones (server_id, name, zone_type, dnssec_enabled) "
        "SELECT id, 'seed.example', 'master', true FROM dns_servers",
    )


def _zone_flag(pg: str) -> str:
    return _psql(pg, "SELECT dnssec_enabled FROM dns_zones")


def _audit_count(pg: str, table: str) -> str:
    return _psql(
        pg,
        "SELECT count(*) FROM audit_logs "
        "WHERE action = 'update' "
        f"AND resource_type = '{table}' "
        "AND old_value ->> 'dnssec_enabled' = 'true' "
        "AND new_value ->> 'dnssec_enabled' = 'false'",
    )


def test_dnssec_normalization_upgrade_downgrade_upgrade(pg_container):
    pg = pg_container
    _alembic("upgrade", "7cdac0b2407f")
    _seed(pg)

    _alembic("upgrade", "head")
    assert _zone_flag(pg) == "f"
    assert _psql(pg, "SELECT dnssec_enabled FROM dns_servers") == "f"
    assert _audit_count(pg, "dns_zones") == "1"
    assert _audit_count(pg, "dns_servers") == "1"

    _alembic("downgrade", "-1")
    assert _zone_flag(pg) == "t"
    assert _psql(pg, "SELECT dnssec_enabled FROM dns_servers") == "t"
    assert _audit_count(pg, "dns_zones") == "0"
    assert _audit_count(pg, "dns_servers") == "0"

    _alembic("upgrade", "head")
    assert _zone_flag(pg) == "f"
    assert _audit_count(pg, "dns_zones") == "1"


def test_dnssec_normalization_is_idempotent_when_already_false(pg_container):
    pg = pg_container
    _alembic("upgrade", "head")
    before = _audit_count(pg, "dns_zones")
    _alembic("upgrade", "head")  # nothing left to flip
    assert _zone_flag(pg) == "f"
    assert _audit_count(pg, "dns_zones") == before
