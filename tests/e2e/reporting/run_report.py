"""Run report writer: ``<run_dir>/report.md``.

The report carries a free-text summary and exactly one

    surfaces exercised: <counts by capability/tier>

line. The line's format: ``surfaces exercised:`` followed by
``; ``-joined capabilities (sorted by name), each rendered as
``<capability>: `` + ``, ``-joined ``<tier>=<count>`` pairs (sorted by
tier); an empty mapping renders ``(none)``. Tiers are the manifest tiers
(container | vm | docs); capabilities are the manifest capability names.
"""
from __future__ import annotations

from pathlib import Path
from typing import Mapping


def surfaces_line(surfaces: Mapping[str, Mapping[str, int]]) -> str:
    """Render the single ``surfaces exercised:`` line (see module docstring)."""
    parts = []
    for capability in sorted(surfaces):
        rendered = ", ".join(
            f"{tier}={count}" for tier, count in sorted(surfaces[capability].items())
        )
        parts.append(f"{capability}: {rendered}" if rendered else f"{capability}: (none)")
    return "surfaces exercised: " + ("; ".join(parts) if parts else "(none)")


def write_run_report(
    run_dir: Path,
    summary: str,
    surfaces: Mapping[str, Mapping[str, int]],
) -> Path:
    """Write ``<run_dir>/report.md`` and return its path."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    text = "\n".join(
        [
            f"# E2E run report — {run_dir.name}",
            "",
            "## Summary",
            "",
            summary.strip(),
            "",
            surfaces_line(surfaces),
            "",
        ]
    )
    path = run_dir / "report.md"
    path.write_text(text, encoding="utf-8")
    return path
