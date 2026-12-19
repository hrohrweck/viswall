"""Offline unit tests for lib/migration_check.py.

No stack or docker needed: the pure helpers (expected_head,
interpret_check, parse_current_revision, write_diff) and the lifecycle
command ordering (via a fake _alembic) are exercised directly.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from lib import migration_check as mc


def _write_version(
    versions_dir: Path,
    name: str,
    revision: str,
    down: str | None,
    *,
    annotated: bool = True,
) -> Path:
    versions_dir.mkdir(parents=True, exist_ok=True)
    down_literal = f"'{down}'" if down is not None else "None"
    if annotated:
        body = (
            "from typing import Union\n"
            f"revision: str = '{revision}'\n"
            f"down_revision: Union[str, None] = {down_literal}\n"
        )
    else:
        body = (
            f"revision = '{revision}'\n"
            f"down_revision = {down_literal}\n"
        )
    path = versions_dir / name
    path.write_text(body, encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# expected_head
# --------------------------------------------------------------------------


def test_expected_head_single_chain(tmp_path: Path) -> None:
    versions = tmp_path / "versions"
    _write_version(versions, "a.py", "aaaaaaaaaaaa", None)
    _write_version(versions, "b.py", "bbbbbbbbbbbb", "aaaaaaaaaaaa")
    _write_version(versions, "c.py", "cccccccccccc", "bbbbbbbbbbbb", annotated=False)
    assert mc.expected_head(versions) == "cccccccccccc"


def test_expected_head_rejects_multiple_heads(tmp_path: Path) -> None:
    versions = tmp_path / "versions"
    _write_version(versions, "a.py", "aaaaaaaaaaaa", None)
    _write_version(versions, "b.py", "bbbbbbbbbbbb", "aaaaaaaaaaaa")
    _write_version(versions, "c.py", "cccccccccccc", "aaaaaaaaaaaa")
    with pytest.raises(mc.MigrationCheckError, match="expected one head"):
        mc.expected_head(versions)


def test_expected_head_rejects_unknown_down_revision(tmp_path: Path) -> None:
    versions = tmp_path / "versions"
    _write_version(versions, "a.py", "aaaaaaaaaaaa", "111111111111")
    with pytest.raises(mc.MigrationCheckError, match="unknown down_revision"):
        mc.expected_head(versions)


def test_expected_head_rejects_empty_dir(tmp_path: Path) -> None:
    with pytest.raises(mc.MigrationCheckError, match="no migration files"):
        mc.expected_head(tmp_path)


def test_real_repo_migration_chain_has_a_single_head() -> None:
    head = mc.expected_head(mc.VERSIONS_DIR)
    assert re.fullmatch(r"[0-9a-f]{12}", head), head


# --------------------------------------------------------------------------
# interpret_check / parse_current_revision
# --------------------------------------------------------------------------

_DRIFT_OUTPUT = """\
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.autogenerate.compare] Detected removed index 'ix_old' on 'things'
ERROR [alembic.util.messaging] New upgrade operations detected: [('remove_index', Index('ix_old'))]
FAILED: New upgrade operations detected: [('remove_index', Index('ix_old'))]
"""


def test_interpret_check_zero_diff() -> None:
    output = (
        "INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.\n"
        f"{mc.ZERO_DIFF_MARKER}\n"
    )
    assert mc.interpret_check(0, output) == ""


def test_interpret_check_returns_drift_lines() -> None:
    drift = mc.interpret_check(255, _DRIFT_OUTPUT)
    assert "FAILED: New upgrade operations detected:" in drift
    assert "Detected removed index 'ix_old' on 'things'" in drift
    assert "Context impl" not in drift


def test_interpret_check_raises_on_unrelated_failure() -> None:
    with pytest.raises(mc.MigrationCheckError, match="ModuleNotFoundError"):
        mc.interpret_check(1, "ModuleNotFoundError: No module named 'alembic'\n")


def test_parse_current_revision() -> None:
    output = (
        "INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.\n"
        "INFO  [alembic.runtime.migration] Will assume transactional DDL.\n"
        "0f2fad827168 (head)\n"
    )
    assert mc.parse_current_revision(output) == "0f2fad827168"


def test_parse_current_revision_raises_when_absent() -> None:
    with pytest.raises(mc.MigrationCheckError, match="expected one current revision"):
        mc.parse_current_revision("INFO  [alembic.runtime.migration] empty\n")


# --------------------------------------------------------------------------
# write_diff
# --------------------------------------------------------------------------


def test_write_diff_writes_artifact_under_run_dir(tmp_path: Path) -> None:
    path = mc.write_diff("FAILED: drift\n", tmp_path)
    assert path == tmp_path / "artifacts" / mc.DIFF_ARTIFACT
    assert path.read_text(encoding="utf-8") == "FAILED: drift\n"


# --------------------------------------------------------------------------
# run_lifecycle command ordering (fake alembic)
# --------------------------------------------------------------------------


def test_run_lifecycle_runs_upgrade_downgrade_upgrade_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = tmp_path / "versions"
    _write_version(versions, "a.py", "aaaaaaaaaaaa", None)
    _write_version(versions, "b.py", "bbbbbbbbbbbb", "aaaaaaaaaaaa")
    calls: list[tuple[str, ...]] = []

    def fake_alembic(
        container: str,
        command: list[str],
        *,
        database_url: str | None = None,
        timeout: float = 120.0,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(command))
        if command == ["current"]:
            return subprocess.CompletedProcess(
                args=command, returncode=0, stdout="bbbbbbbbbbbb (head)\n", stderr=""
            )
        if command == ["check"]:
            return subprocess.CompletedProcess(
                args=command,
                returncode=0,
                stdout=f"{mc.ZERO_DIFF_MARKER}\n",
                stderr="",
            )
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout="", stderr=""
        )

    monkeypatch.setattr(mc, "_alembic", fake_alembic)
    result = mc.run_lifecycle(
        "stack-api-gateway-1", versions_dir=versions, database_url="postgresql+asyncpg://x/y"
    )

    assert calls == [
        ("upgrade", "head"),
        ("downgrade", "-1"),
        ("upgrade", "head"),
        ("current",),
        ("check",),
    ]
    assert result == mc.LifecycleResult(
        expected_head="bbbbbbbbbbbb",
        current_revision="bbbbbbbbbbbb",
        drift="",
    )
    assert result.ok


def test_run_lifecycle_raises_when_a_step_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = tmp_path / "versions"
    _write_version(versions, "a.py", "aaaaaaaaaaaa", None)
    calls: list[tuple[str, ...]] = []

    def fake_alembic(
        container: str,
        command: list[str],
        *,
        database_url: str | None = None,
        timeout: float = 120.0,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(command))
        if command[0] == "downgrade":
            return subprocess.CompletedProcess(
                args=command, returncode=1, stdout="", stderr="downgrade exploded\n"
            )
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout="", stderr=""
        )

    monkeypatch.setattr(mc, "_alembic", fake_alembic)
    with pytest.raises(mc.MigrationCheckError, match="alembic downgrade -1 failed"):
        mc.run_lifecycle("stack-api-gateway-1", versions_dir=versions)
    assert calls == [("upgrade", "head"), ("downgrade", "-1")]


def test_cli_expected_head(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    versions = tmp_path / "versions"
    _write_version(versions, "a.py", "aaaaaaaaaaaa", None)
    assert mc.main(["expected-head", "--versions-dir", str(versions)]) == 0
    assert capsys.readouterr().out.strip() == "aaaaaaaaaaaa"
