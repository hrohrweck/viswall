"""Tests for reporting.defect_writer.

Covers the contract: one markdown file per defect, update-not-duplicate
on re-write, deterministic stable IDs, required repro command, advisory
suggestion rendering, and plain markdown (no YAML front-matter).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest

from reporting.defect_writer import (
    Defect,
    Evidence,
    Stack,
    ValidationError,
    defect_id,
    write,
)

T1 = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 12, 19, 12, 5, 0, tzinfo=timezone.utc)


def make_defect(**overrides) -> Defect:
    fields: dict = {
        "capability": "firewall",
        "layer": "api",
        "severity": "blocker",
        "repro": "pytest tests/e2e/test_firewall.py::test_create -v",
        "expected": "rule appears in table inet viswall",
        "observed": "409 Conflict on POST /firewall/rules",
        "stack": Stack(id="viswall-main", commit="1a2b3c4"),
        "test_node_id": "tests/e2e/test_firewall.py::test_create",
        "evidence": [Evidence("first failure excerpt")],
    }
    fields.update(overrides)
    return Defect(**fields)


def test_write_then_rewrite_updates_one_file(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    path = write(make_defect(), run_dir, now=T1)
    assert list((run_dir / "defects").glob("*.md")) == [path]

    updated = make_defect(
        status="known",
        evidence=[Evidence("second failure excerpt")],
    )
    path2 = write(updated, run_dir, now=T2)
    assert path2 == path
    assert list((run_dir / "defects").glob("*.md")) == [path]  # exactly one file

    text = path.read_text()
    assert "2026-12-19T12:00:00" in text
    assert "first failure excerpt" in text
    assert "2026-12-19T12:05:00" in text  # appended with a new timestamp
    assert "second failure excerpt" in text
    assert "- Status: known" in text  # status refreshed
    assert "- Status: open" not in text


def test_rewrite_with_identical_stamped_evidence_does_not_duplicate(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    stamped = Evidence("same excerpt", timestamp="2026-12-19T12:00:00+00:00")
    path = write(make_defect(evidence=[stamped]), run_dir)
    write(make_defect(evidence=[stamped]), run_dir)
    assert path.read_text().count("same excerpt") == 1


def test_missing_repro_raises():
    with pytest.raises(ValidationError):
        make_defect(repro="")
    with pytest.raises(ValidationError):
        make_defect(repro="   ")


def test_id_deterministic_across_instances_and_runs(tmp_path):
    defect = make_defect()
    assert defect_id(defect) == defect_id(make_defect())
    path_a = write(make_defect(), tmp_path / "run_a", now=T1)
    path_b = write(make_defect(), tmp_path / "run_b", now=T1)
    assert path_a.name == path_b.name == f"{defect_id(defect)}.md"


def test_id_format():
    match = re.fullmatch(r"E2E-([a-z0-9-]+)-(\d{3})", defect_id(make_defect()))
    assert match is not None
    assert match.group(1) == "firewall"


def test_suggestion_rendered_as_advisory(tmp_path):
    path = write(
        make_defect(suggestion="raise the retry budget"), tmp_path / "with"
    )
    text = path.read_text()
    assert "## Advisory suggestion (unverified)" in text
    assert "raise the retry budget" in text

    plain = write(make_defect(suggestion=None), tmp_path / "without")
    assert "Advisory suggestion" not in plain.read_text()


def test_plain_markdown_no_front_matter(tmp_path):
    path = write(make_defect(), tmp_path / "plain")
    assert not path.read_text().lstrip().startswith("---")
