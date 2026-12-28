"""Regression tests for scripts/deploy.sh loud pre-flight failures (todo 25).

GAP-8: the deploy used to fall back to origin/main when the release SHA was
unknown (deploying code that was never built into the pushed images) and to
continue the stack update when pg_dump failed (migrating a live DB with no
fresh backup). Both paths now abort with exit 2 BEFORE any server state
changes; the postgres-not-running skip keeps its old semantics.

Isolation: the server checkout is a throwaway git repo whose origin is a
local seed repo, so ``git fetch``/``cat-file``/``reset`` are genuine but
network-free; docker and curl are logging shims on PATH, and DEPLOY_DIR /
BACKUP_DIR / XDG_CACHE_HOME point at tmp dirs, so a run never touches
/opt/viswall, the real compose stack, or ~/.cache (the script's re-exec
copies itself into the tmp XDG_CACHE_HOME).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy.sh"

# The suite's autouse ``no_real_subprocess`` fixture blocks subprocess.run/Popen
# for the IMPORTER modules; this test deliberately runs deploy.sh under a
# throwaway git repo and shimmed binaries, so it binds the real Popen at module
# import time (the monkeypatch only rebinds the module attributes — and even the
# real subprocess.run body would hit the patched module-level Popen).
_POPEN = subprocess.Popen

#: A syntactically valid 40-hex SHA that no throwaway repo will ever contain.
UNKNOWN_SHA = "1234567890abcdef1234567890abcdef12345678"

TAG = "sha-test123"


def _git(cwd: Path, *args: str) -> str:
    proc = _POPEN(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, f"git {args} failed: {err}"
    return out.strip()


@pytest.fixture
def server(tmp_path: Path) -> tuple[Path, str]:
    """A throwaway server checkout: seed repo (acts as origin) + clone."""
    seed = tmp_path / "seed"
    compose = seed / "deployments" / "docker"
    compose.mkdir(parents=True)
    (compose / "docker-compose.yml").write_text("# stub\n")
    (compose / "docker-compose.prod.yml").write_text("# stub\n")
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    deploy_dir = tmp_path / "server"
    _git(tmp_path, "clone", "-q", str(seed), str(deploy_dir))
    return deploy_dir, _git(deploy_dir, "rev-parse", "HEAD")


def _write_shims(bindir: Path) -> None:
    bindir.mkdir(parents=True, exist_ok=True)
    (bindir / "docker").write_text(
        "#!/bin/sh\n"
        "echo \"docker $*\" >> \"$DEPLOY_FAKE_DOCKER_LOG\"\n"
        "case \" $* \" in\n"
        '  *" ps --services --filter status=running "*)\n'
        '    [ "${FAKE_POSTGRES_RUNNING:-}" = "1" ] && echo postgres\n'
        "    exit 0 ;;\n"
        '  *" exec -T postgres psql "*)\n'
        '    [ -n "${FAKE_DB_REVISION:-}" ] && echo "  ${FAKE_DB_REVISION}  "\n'
        "    exit 0 ;;\n"
        '  *" run --rm --no-deps api-gateway python -m alembic heads "*)\n'
        '    [ -n "${FAKE_IMAGE_HEADS:-}" ] && echo "${FAKE_IMAGE_HEADS} (head)"\n'
        "    exit 0 ;;\n"
        '  *" exec -T api-gateway python3 "*)\n'
        '    [ "${FAKE_API_UNHEALTHY:-}" = "1" ] && exit 1\n'
        "    exit 0 ;;\n"
        '  *" up -d "*)\n'
        '    [ -f "${DEPLOY_DIR:-/nonexistent}/.migrations-this-deploy" ] && echo "marker-present-at-up" >> "$DEPLOY_FAKE_DOCKER_LOG"\n'
        "    exit 0 ;;\n"
        '  *" exec -T postgres pg_dump "*)\n'
        '    if [ "${FAKE_PG_DUMP_FAIL:-}" = "1" ]; then\n'
        "      echo 'pg_dump: fake failure' >&2\n"
        "      exit 1\n"
        "    fi\n"
        "    printf '%s\\n' '-- fake dump --'\n"
        "    exit 0 ;;\n"
        "esac\n"
        "exit 0\n"
    )
    (bindir / "docker").chmod(0o755)
    (bindir / "curl").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "curl").chmod(0o755)


def _run_deploy(
    server: tuple[Path, str],
    tmp_path: Path,
    sha: str,
    extra_env: dict[str, str] | None = None,
    extra_args: list[str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    deploy_dir, _ = server
    bindir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _write_shims(bindir)
    env = dict(os.environ)
    env.update(
        {
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "DEPLOY_DIR": str(deploy_dir),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "BACKUP_DIR": str(tmp_path / "backups"),
            "PUBLIC_HEALTH_URL": "http://fake-public-health/",
            "HEALTH_TIMEOUT": "10",
            "DEPLOY_FAKE_DOCKER_LOG": str(docker_log),
            "SMOKE_USERNAME": "",
            "SMOKE_PASSWORD": "",
        }
    )
    if extra_env:
        env.update(extra_env)
    proc = _POPEN(
        ["bash", str(SCRIPT), *(extra_args or []), TAG, sha],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    out, err = proc.communicate(timeout=60)
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err), docker_log


def _recorded(docker_log: Path) -> list[str]:
    if not docker_log.exists():
        return []
    return docker_log.read_text().splitlines()


class TestMissingShaAborts:
    def test_unknown_sha_exits_2_before_touching_the_server(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        deploy_dir, sha = server

        result, docker_log = _run_deploy(
            server, tmp_path, UNKNOWN_SHA, extra_env={"FAKE_POSTGRES_RUNNING": "1"}
        )

        assert result.returncode == 2
        assert "FAIL: release SHA" in result.stdout
        assert "not found on origin" in result.stdout
        assert _recorded(docker_log) == []  # no ps, no dump, no pull, no up
        assert _git(deploy_dir, "rev-parse", "HEAD") == sha  # checkout untouched


class TestFailedBackupAborts:
    def test_pg_dump_failure_exits_2_before_stack_update(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        _, sha = server

        result, docker_log = _run_deploy(
            server,
            tmp_path,
            sha,
            extra_env={"FAKE_POSTGRES_RUNNING": "1", "FAKE_PG_DUMP_FAIL": "1"},
        )

        assert result.returncode == 2
        assert "FAIL: pg_dump" in result.stdout
        calls = _recorded(docker_log)
        assert any("pg_dump" in c for c in calls)  # the dump was attempted
        assert not any(" pull" in c for c in calls)
        assert not any("up -d" in c for c in calls)  # the stack was never applied


class TestHappyPath:
    def test_known_sha_and_successful_backup_reach_the_up_step(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        _, sha = server

        result, docker_log = _run_deploy(
            server, tmp_path, sha, extra_env={"FAKE_POSTGRES_RUNNING": "1"}
        )

        assert result.returncode == 0, result.stderr
        assert f"Deployed {TAG} ({sha}) successfully" in result.stdout
        calls = _recorded(docker_log)
        assert any("up -d --remove-orphans" in c for c in calls)
        backups = list((tmp_path / "backups").glob("viswall-*.sql.gz"))
        assert len(backups) == 1
        assert backups[0].stat().st_size > 0

    def test_postgres_not_running_still_skips_backup_and_deploys(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        _, sha = server

        result, docker_log = _run_deploy(server, tmp_path, sha)

        assert result.returncode == 0, result.stderr
        assert "postgres not running — skipping backup" in result.stdout
        calls = _recorded(docker_log)
        assert not any("pg_dump" in c for c in calls)
        assert any("up -d --remove-orphans" in c for c in calls)
        assert not (tmp_path / "backups").exists() or list(
            (tmp_path / "backups").glob("viswall-*.sql.gz")
        ) == []


class TestMigrationGate:
    def test_no_migration_deploy_proceeds_without_marker(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        deploy_dir, sha = server
        result, docker_log = _run_deploy(
            server,
            tmp_path,
            sha,
            extra_env={
                "FAKE_POSTGRES_RUNNING": "1",
                "FAKE_DB_REVISION": "aaa111",
                "FAKE_IMAGE_HEADS": "aaa111",
            },
        )

        assert result.returncode == 0, result.stderr
        assert "Deployed" in result.stdout
        assert not (deploy_dir / ".migrations-this-deploy").exists()
        assert any("up -d" in c for c in _recorded(docker_log))

    def test_migration_deploy_blocked_without_flag(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        deploy_dir, sha = server
        result, docker_log = _run_deploy(
            server,
            tmp_path,
            sha,
            extra_env={
                "FAKE_POSTGRES_RUNNING": "1",
                "FAKE_DB_REVISION": "aaa111",
                "FAKE_IMAGE_HEADS": "bbb222",
            },
        )

        assert result.returncode == 2
        assert "FAIL: deploy carries DB migrations" in result.stdout
        assert "rerun with --allow-migrations" in result.stdout
        assert not any("up -d" in c for c in _recorded(docker_log))
        assert not (deploy_dir / ".migrations-this-deploy").exists()

    def test_migration_deploy_with_flag_writes_marker_and_clears_on_success(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        deploy_dir, sha = server
        result, docker_log = _run_deploy(
            server,
            tmp_path,
            sha,
            extra_args=["--allow-migrations"],
            extra_env={
                "FAKE_POSTGRES_RUNNING": "1",
                "FAKE_DB_REVISION": "aaa111",
                "FAKE_IMAGE_HEADS": "bbb222",
            },
        )

        assert result.returncode == 0, result.stderr
        assert any("marker-present-at-up" in c for c in _recorded(docker_log))
        assert not (deploy_dir / ".migrations-this-deploy").exists()

    def test_marker_disables_auto_rollback(
        self, server: tuple[Path, str], tmp_path: Path
    ) -> None:
        deploy_dir, sha = server
        (deploy_dir / ".migrations-this-deploy").write_text("sha-previous")
        result, docker_log = _run_deploy(
            server,
            tmp_path,
            sha,
            extra_env={
                "FAKE_POSTGRES_RUNNING": "1",
                "FAKE_API_UNHEALTHY": "1",
                "HEALTH_TIMEOUT": "2",
            },
        )

        assert result.returncode == 1
        assert "auto-rollback disabled" in result.stdout
        ups = [c for c in _recorded(docker_log) if "up -d" in c]
        assert len(ups) == 1  # the deploy's own apply; no rollback `up`
        assert (deploy_dir / ".migrations-this-deploy").exists()
