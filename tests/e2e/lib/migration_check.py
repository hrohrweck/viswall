"""Alembic migration head and model/migration zero-diff helpers for E2E.

Alembic runs inside the api-gateway container (workdir /app: alembic.ini,
migrations/, shared.models, DATABASE_URL). Its alembic 1.13.1 supports
`alembic check` (autogenerate zero-diff without writing a revision file).
`run_lifecycle` (and the CLI) drives upgrade head -> downgrade -1 ->
upgrade head -> check; the parsing helpers are offline-testable.
"""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

VERSIONS_DIR = (
    Path(__file__).resolve().parents[3]
    / "services"
    / "api-gateway"
    / "migrations"
    / "versions"
)
ZERO_DIFF_MARKER = "No new upgrade operations detected."
ALEMBIC_CMD = ("python", "-m", "alembic")
DIFF_ARTIFACT = "migrations_autogenerate_diff.txt"
_REVISION_LINE = re.compile(r"^([0-9a-fA-F]+)\s*(?:\(head\))?$")


class MigrationCheckError(Exception):
    """Alembic failed in a way that is not a reported model/migration drift."""


@dataclass(frozen=True)
class LifecycleResult:
    expected_head: str
    current_revision: str
    drift: str

    @property
    def ok(self) -> bool:
        return not self.drift


def _string_values(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return tuple(v for element in node.elts for v in _string_values(element))
    return ()


def _parse_version_file(path: Path) -> tuple[str, tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    revision: str | None = None
    down_revision: tuple[str, ...] = ()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        else:
            continue
        if node.value is None:
            continue
        if "revision" in targets:
            values = _string_values(node.value)
            if len(values) == 1:
                revision = values[0]
        elif "down_revision" in targets:
            down_revision = _string_values(node.value)
    if revision is None:
        raise MigrationCheckError(f"{path}: no string `revision` assignment")
    return revision, down_revision


def expected_head(versions_dir: Path = VERSIONS_DIR) -> str:
    """Compute the repo's single Alembic head from the migration files."""
    versions_dir = Path(versions_dir)
    revisions: dict[str, tuple[str, ...]] = {}
    for path in sorted(versions_dir.glob("*.py")):
        revision, downs = _parse_version_file(path)
        if revision in revisions:
            raise MigrationCheckError(f"duplicate revision {revision!r} in {path}")
        revisions[revision] = downs
    if not revisions:
        raise MigrationCheckError(f"no migration files under {versions_dir}")
    referenced: set[str] = set()
    for revision, downs in revisions.items():
        for down in downs:
            if down not in revisions:
                raise MigrationCheckError(
                    f"revision {revision!r} has unknown down_revision {down!r}"
                )
            referenced.add(down)
    heads = sorted(set(revisions) - referenced)
    if len(heads) != 1:
        raise MigrationCheckError(f"expected one head in {versions_dir}, found {heads}")
    return heads[0]


def interpret_check(returncode: int, output: str) -> str:
    """Return '' for verified zero-diff, else drift text; raise on other failure."""
    if returncode == 0 and ZERO_DIFF_MARKER in output:
        return ""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    failed = [l for l in lines if l.startswith("FAILED: New upgrade operations detected:")]
    compare = [l for l in lines if "[alembic.autogenerate.compare]" in l]
    drift = failed + [l for l in compare if l not in failed]
    if not drift:
        drift = [l for l in lines if "New upgrade operations" in l]
    if drift:
        return "\n".join(drift)
    raise MigrationCheckError(f"alembic check failed (rc={returncode}): {output[-1500:]}")


def parse_current_revision(output: str) -> str:
    found = [
        match.group(1)
        for line in output.splitlines()
        if (match := _REVISION_LINE.match(line.strip()))
    ]
    if len(found) != 1:
        raise MigrationCheckError(
            f"expected one current revision, found {found}: {output[-1000:]}"
        )
    return found[0]


def write_diff(
    drift: str, run_dir: Path, *, filename: str = DIFF_ARTIFACT
) -> Path:
    """Write the autogenerate diff artifact under <run_dir>/artifacts/."""
    artifacts_dir = Path(run_dir) / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    path = artifacts_dir / filename
    path.write_text(drift.rstrip("\n") + "\n", encoding="utf-8")
    return path


def _alembic(
    container: str,
    command: list[str],
    *,
    database_url: str | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    argv = ["docker", "exec"]
    if database_url:
        argv += ["-e", f"DATABASE_URL={database_url}"]
    argv += [container, *ALEMBIC_CMD, *command]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MigrationCheckError(f"failed to run {' '.join(argv)}: {exc}") from exc


def _run_step(
    container: str,
    command: list[str],
    *,
    database_url: str | None = None,
    timeout: float = 180.0,
) -> str:
    proc = _alembic(container, command, database_url=database_url, timeout=timeout)
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        raise MigrationCheckError(
            f"alembic {' '.join(command)} failed (rc={proc.returncode}): {output[-1500:]}"
        )
    return output


def check_zero_diff(
    container: str, *, database_url: str | None = None, timeout: float = 120.0
) -> str:
    """Run `alembic check` against the live DB; '' means zero drift."""
    proc = _alembic(container, ["check"], database_url=database_url, timeout=timeout)
    return interpret_check(proc.returncode, proc.stdout + proc.stderr)


def current_revision(
    container: str, *, database_url: str | None = None, timeout: float = 60.0
) -> str:
    output = _run_step(container, ["current"], database_url=database_url, timeout=timeout)
    return parse_current_revision(output)


def run_lifecycle(
    container: str,
    *,
    database_url: str | None = None,
    versions_dir: Path = VERSIONS_DIR,
    timeout: float = 180.0,
) -> LifecycleResult:
    """upgrade head -> downgrade -1 -> upgrade head -> zero-diff check."""
    head = expected_head(versions_dir)
    for command in (["upgrade", "head"], ["downgrade", "-1"], ["upgrade", "head"]):
        _run_step(container, command, database_url=database_url, timeout=timeout)
    current = current_revision(container, database_url=database_url, timeout=timeout)
    drift = check_zero_diff(container, database_url=database_url, timeout=timeout)
    return LifecycleResult(expected_head=head, current_revision=current, drift=drift)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Alembic head + zero-diff checks.")
    sub = parser.add_subparsers(dest="command", required=True)
    head_cmd = sub.add_parser("expected-head", help="print repo head revision")
    head_cmd.add_argument("--versions-dir", type=Path, default=VERSIONS_DIR)
    for name, help_text in (
        ("check", "zero-diff check on live DB"),
        ("lifecycle", "upgrade head -> downgrade -1 -> upgrade -> check"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--container", required=True)
        cmd.add_argument("--database-url")
        cmd.add_argument("--run-dir", type=Path)
        if name == "lifecycle":
            cmd.add_argument("--versions-dir", type=Path, default=VERSIONS_DIR)
    return parser


def _finish_drift(drift: str, run_dir: Path | None) -> int:
    if run_dir:
        print(f"diff written to {write_diff(drift, run_dir)}")
    print(drift)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "expected-head":
            print(expected_head(args.versions_dir))
            return 0
        if args.command == "check":
            drift = check_zero_diff(args.container, database_url=args.database_url)
            if drift:
                return _finish_drift(drift, args.run_dir)
            print("zero drift: no new upgrade operations detected")
            return 0
        result = run_lifecycle(
            args.container,
            database_url=args.database_url,
            versions_dir=args.versions_dir,
        )
        print(f"expected head: {result.expected_head}")
        print(f"current revision: {result.current_revision}")
        if result.drift:
            return _finish_drift(result.drift, args.run_dir)
        print("zero drift: no new upgrade operations detected")
        return 0
    except MigrationCheckError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
