"""Stack-backed first-boot, Alembic and model/migration drift tests.

Run by the smoke selection (`make e2e`, `-m container`; no capability
marker). The runner boots a fresh per-run Postgres data volume: the
api-gateway image entrypoint runs `python -m alembic upgrade head` before
gunicorn, and main.py's lifespan runs init_db() -> alembic upgrade head
followed by bootstrap_first_admin() on the empty users table.

These tests prove the stack came up through that lane rather than
create_all (which never writes an alembic_version row):
  1. alembic_version holds exactly the repo's computed single head.
  2. The migrated schema tables exist and the bootstrapped admin is the
     only user (bootstrap fills an empty users table from ADMIN_* and has
     no built-in default credentials).
  3. `alembic check` against the live DB reports zero pending upgrade
     operations; drift writes a defect markdown under E2E_RUN_DIR/defects
     and fails the run.

Missing E2E_* environment raises lib.bootstrap.BootstrapError - never a
skip. Offline runs deselect both stack tiers with
-m "not container and not vm".
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import httpx
import pytest

from lib import migration_check as mc
from lib.bootstrap import BootstrapError
from reporting import defect_writer

pytestmark = pytest.mark.container

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONS_DIR = REPO_ROOT / "services" / "api-gateway" / "migrations" / "versions"


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise BootstrapError(
            f"missing {name} - stack-backed tests run through `make e2e` "
            "(tests/e2e/README.md); plain offline runs use "
            "-m 'not container and not vm'"
        )
    return value


def _run(
    argv: list[str], *, timeout: float = 60.0
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BootstrapError(f"failed to run {' '.join(argv)}: {exc}") from exc


def _stack_sql(query: str) -> str:
    stack_id = _env("E2E_STACK_ID")
    container = f"{stack_id}-postgres-1"
    proc = _run(
        [
            "docker",
            "exec",
            container,
            "psql",
            "-U",
            "viswall",
            "-d",
            "viswall",
            "-v",
            "ON_ERROR_STOP=1",
            "-tAc",
            query,
        ]
    )
    if proc.returncode != 0:
        raise BootstrapError(
            f"psql query failed via {container} (rc={proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


def _test_command(request: pytest.FixtureRequest) -> tuple[str, str]:
    node_id = request.node.nodeid
    path = node_id if node_id.startswith("tests/e2e/") else f"tests/e2e/{node_id}"
    return node_id, f"tests/e2e/.venv/bin/python -m pytest {path} -q"


def test_alembic_version_is_the_repo_head(bootstrap) -> None:
    expected = mc.expected_head(VERSIONS_DIR)
    rows = _stack_sql("SELECT version_num FROM alembic_version")
    assert rows.splitlines() == [expected], (
        f"live alembic_version must hold exactly the repo head {expected!r}; "
        f"got {rows!r} (create_all would leave no alembic_version row)"
    )


def test_migrated_schema_tables_exist(bootstrap) -> None:
    rows = _stack_sql(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
        "AND tablename IN ('alembic_version', 'users', 'instances', "
        "'audit_logs', 'metric_snapshots')"
    )
    assert set(rows.splitlines()) == {
        "alembic_version",
        "users",
        "instances",
        "audit_logs",
        "metric_snapshots",
    }


def test_bootstrapped_admin_is_the_only_user(bootstrap, api_client) -> None:
    me = api_client.get("/auth/me")
    assert me.status_code == 200, me.text
    admin = me.json()
    assert admin["username"] == _env("E2E_ADMIN_USERNAME")
    assert admin["email"] == _env("E2E_ADMIN_EMAIL")
    assert admin["role"] == "superadmin"

    users = api_client.get("/users")
    assert users.status_code == 200, users.text
    listed = users.json()
    assert [(user["username"], user["role"]) for user in listed] == [
        (_env("E2E_ADMIN_USERNAME"), "superadmin")
    ], (
        "first-boot bootstrap creates exactly one superadmin on the empty "
        f"users table and invents no default admin; got {listed!r}"
    )

    instances = api_client.get("/instances")
    assert instances.status_code == 200, instances.text
    assert [instance["id"] for instance in instances.json()] == [
        bootstrap.instance["id"]
    ]

    default_login = httpx.post(
        f"{bootstrap.api_url}/auth/login",
        json={"username": "admin", "password": "admin"},
        timeout=10.0,
    )
    assert default_login.status_code == 401, (
        "no built-in default admin credentials may exist: "
        f"POST /auth/login admin/admin returned {default_login.status_code}"
    )


def test_model_migration_zero_diff(
    bootstrap, request: pytest.FixtureRequest
) -> None:
    stack_id = _env("E2E_STACK_ID")
    commit = _env("E2E_COMMIT")
    run_dir = Path(_env("E2E_RUN_DIR"))
    container = f"{stack_id}-api-gateway-1"

    drift = mc.check_zero_diff(container)
    if not drift:
        return

    diff_path = mc.write_diff(drift, run_dir)
    node_id, repro = _test_command(request)
    defect = defect_writer.Defect(
        capability="deploy",
        layer="migrations",
        severity=defect_writer.Severity.BLOCKER,
        repro=repro,
        expected=(
            "`alembic check` against the live database reports zero pending "
            "upgrade operations: shared/models.py matches the schema produced "
            "by the migration chain (alembic upgrade head)."
        ),
        observed=drift,
        stack=defect_writer.Stack(id=stack_id, commit=commit),
        test_node_id=node_id,
        artifacts=(str(diff_path),),
        evidence=(defect_writer.Evidence(excerpt=drift),),
    )
    defect_path = defect_writer.write(defect, run_dir)
    pytest.fail(
        f"model/migration drift detected; defect written to {defect_path} "
        f"(diff artifact: {diff_path}):\n{drift}"
    )
