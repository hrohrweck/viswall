"""Tests for reporting.run_report: summary plus the surfaces-exercised line."""
from __future__ import annotations

from reporting.run_report import write_run_report


def surfaces_lines(report_text: str) -> list[str]:
    return [
        line
        for line in report_text.splitlines()
        if line.startswith("surfaces exercised:")
    ]


def test_report_summary_and_exactly_one_surfaces_line(tmp_path):
    run_dir = tmp_path / "runs" / "r7"
    path = write_run_report(
        run_dir,
        summary="6 passed, 2 defects filed",
        surfaces={"firewall": {"container": 5, "docs": 2}, "vpn": {"vm": 3}},
    )
    assert path == run_dir / "report.md"
    text = path.read_text()
    assert surfaces_lines(text) == [
        "surfaces exercised: firewall: container=5, docs=2; vpn: vm=3"
    ]
    assert "6 passed, 2 defects filed" in text


def test_surfaces_line_empty(tmp_path):
    path = write_run_report(tmp_path / "r8", summary="nothing ran", surfaces={})
    assert surfaces_lines(path.read_text()) == ["surfaces exercised: (none)"]
