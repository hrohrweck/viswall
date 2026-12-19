"""Defect emission for the docs oracle lane.

One markdown defect entry per oracle test (stable E2E-docs-<nnn> IDs,
update-in-place on re-run — see reporting/defect_writer), written under
E2E_RUN_DIR/defects/ when the runner exported it, else under the
deterministic, gitignored tests/e2e/runs/docs/ default — plain offline
pytest runs never dirty tracked files. Each entry references a JSON
findings artifact next to it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from reporting.defect_writer import Defect, Evidence, Stack, write
from scan import Finding

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RUN_DIR = REPO_ROOT / "tests/e2e" / "runs" / "docs"


def resolve_run_dir() -> Path:
    """E2E_RUN_DIR when the runner exported it, else runs/docs (gitignored)."""
    env_run_dir = os.environ.get("E2E_RUN_DIR")
    return Path(env_run_dir) if env_run_dir else DEFAULT_RUN_DIR


def current_stack() -> Stack:
    """The stack under test, or 'offline' when no E2E env is present."""
    return Stack(
        id=os.environ.get("E2E_STACK_ID", "offline"),
        commit=os.environ.get("E2E_COMMIT", "offline"),
    )


def emit_defect(
    findings: list[Finding],
    *,
    test_node_id: str,
    repro: str,
    expected: str,
    suggestion: str | None = None,
) -> Path:
    """Render one E2E-docs-* defect entry from a finding list.

    Raises ValueError on empty findings — there is nothing to report.
    """
    if not findings:
        raise ValueError("emit_defect: nothing to report (findings list is empty)")
    ordered = sorted(findings, key=lambda f: (f.doc, f.line, f.rule, f.message))
    run_dir = resolve_run_dir()
    artifact_dir = run_dir / "docs-findings"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact = artifact_dir / f"{test_node_id.rsplit('::', 1)[-1]}.json"
    artifact.write_text(
        json.dumps(
            [
                {"rule": f.rule, "doc": f.doc, "line": f.line, "message": f.message}
                for f in ordered
            ],
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    defect = Defect(
        capability="docs",
        layer="documentation",
        severity="doc",
        repro=repro,
        expected=expected,
        observed="\n".join(f"- {f.doc}:{f.line}: {f.message}" for f in ordered),
        stack=current_stack(),
        test_node_id=test_node_id,
        artifacts=(str(artifact),),
        suggestion=suggestion,
        evidence=tuple(
            Evidence(excerpt=f"{f.doc}:{f.line}: {f.message}") for f in ordered
        ),
    )
    return write(defect, run_dir)
