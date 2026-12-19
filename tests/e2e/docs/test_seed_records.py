"""Offline checks for the committed E2E seed records.

Validates that tests/e2e/seed-defects/ stays consistent with the
defect_writer contract (one E2E-<capability>-<nnn>.md per entry, ID
resolvable from the Key line, no duplicate IDs), that the defect topics
the E2E work surfaced are all still recorded, that SCOPE.md carries the
named scope records, and that docs/followups.md is still marked DRAFT and
covers the required follow-up items.

Pure file checks — no stack, no network. Re-run the generator
(tests/e2e/seed-defects/generate.py) to regenerate; this suite only reads.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from reporting.defect_writer import Defect, Stack, defect_id

REPO_ROOT = Path(__file__).resolve().parents[3]
SEED_DIR = REPO_ROOT / "tests/e2e/seed-defects"
DEFECTS_DIR = SEED_DIR / "defects"

pytestmark = pytest.mark.docs

# The defect keys the E2E work surfaced — each MUST have a seed entry
# (generator + this list are the two halves of the registry; if the
# generator renames a key, this pin fails on purpose).
REQUIRED_KEYS: tuple[str, ...] = (
    # open/known product defects
    "deploy|test_bootstrap_migrations.py::test_model_migration_zero_diff",
    "deploy|compose-up-starts-privileged-agents",
    "deploy|agent-gateway-url-hardcoded-localhost",
    "dns|dns-publish-addr-defaults-to-production-ip",
    "mail|external-mail-volume-must-pre-exist",
    "mail|ollama-no-profile-unbounded-model-pull",
    "web|compose-nginx-host-nginx-parity-gap",
    # refixed on this branch
    "deploy|compose-project-name-and-subnet-parameterized",
    "auth|instances-create-ignored-requested-api-key",
    "web|nginx-entrypoint-envsubst-blanks-nginx-vars",
    "web|nginx-upstream-port-and-api-prefix",
    # docs oracle lane (keys identical to docs/defects.py emission)
    "docs|tests/e2e/docs/test_doc_oracles.py::test_env_documentation_matches_stack_truth",
    "docs|tests/e2e/docs/test_doc_oracles.py::test_tested_flows_are_documented_with_valid_commands",
    "docs|tests/e2e/docs/test_doc_oracles.py::test_doc_claims_match_source_of_truth",
    "docs|tests/e2e/docs/test_doc_oracles.py::test_documented_destructive_ops_carry_warnings",
)

_ID_RE = re.compile(r"^E2E-[a-z0-9]+-\d{3}$")


def _seed_files() -> list[Path]:
    return sorted(DEFECTS_DIR.glob("E2E-*.md"))


def _field(text: str, name: str) -> str:
    """Value of a top-level ``- Name: value`` field, '' when absent."""
    for line in text.splitlines():
        if line.startswith(f"- {name}: "):
            return line[len(f"- {name}: ") :].strip()
    return ""


def _section(text: str, heading: str) -> str:
    """Body of a ``## Heading`` section, '' when absent."""
    lines = text.splitlines()
    try:
        start = lines.index(f"## {heading}") + 1
    except ValueError:
        return ""
    body: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body).strip()


# --------------------------------------------------------------------------
# Per-entry contract
# --------------------------------------------------------------------------

def test_every_seed_entry_is_parseable_and_id_matches_writer() -> None:
    files = _seed_files()
    assert files, "no seed defects generated — run tests/e2e/seed-defects/generate.py"
    for path in files:
        text = path.read_text(encoding="utf-8")
        heading = text.splitlines()[0].lstrip("# ").strip()
        assert _ID_RE.match(heading), f"{path.name}: heading {heading!r} is not an E2E ID"
        assert path.stem == heading, f"{path.name}: filename disagrees with heading"

        key = _field(text, "Key")
        assert "|" in key, f"{path.name}: Key line must be '<capability>|<node id>'"
        capability, _, node_id = key.partition("|")
        # reconstruct the writer's canonical ID from the parsed fields
        defect = Defect(
            capability=capability,
            layer=_field(text, "Layer"),
            severity=_field(text, "Severity"),
            repro=_field(text, "Repro").strip("`"),
            expected=_section(text, "Expected"),
            observed=_section(text, "Observed"),
            stack=Stack(id=_field(text, "Stack").split(" @ ")[0], commit="x"),
            test_node_id=node_id,
        )
        assert defect_id(defect) == heading, (
            f"{path.name}: ID not resolvable from key {key!r} via defect_writer"
        )


def test_every_seed_entry_has_the_required_fields() -> None:
    for path in _seed_files():
        text = path.read_text(encoding="utf-8")
        for field in ("Key", "Capability", "Layer", "Severity", "Status", "Stack", "Repro"):
            assert _field(text, field), f"{path.name}: missing/empty field {field}"
        assert _field(text, "Repro").startswith("`") and _field(text, "Repro").endswith("`"), (
            f"{path.name}: Repro must be a backticked exact command"
        )
        for section in ("Expected", "Observed", "Evidence"):
            assert _section(text, section), f"{path.name}: missing/empty section {section}"
        assert _field(text, "Severity") in {"blocker", "major", "minor", "doc"}, path.name
        assert _field(text, "Status") in {"open", "known", "refixed"}, path.name


def test_no_duplicate_ids_or_keys_in_seed_dir() -> None:
    files = _seed_files()
    ids = [path.stem for path in files]
    keys = [_field(path.read_text(encoding="utf-8"), "Key") for path in files]
    assert len(set(ids)) == len(ids), f"duplicate defect IDs: {ids}"
    assert len(set(keys)) == len(keys), f"duplicate defect keys: {keys}"


def test_required_defect_topics_are_all_covered() -> None:
    keys = {_field(path.read_text(encoding="utf-8"), "Key") for path in _seed_files()}
    missing = [key for key in REQUIRED_KEYS if key not in keys]
    assert not missing, f"seed entries missing for: {missing}"


# --------------------------------------------------------------------------
# SCOPE records
# --------------------------------------------------------------------------

def test_scope_records_exist_for_dhcp_sogo_and_node_agent_apply() -> None:
    text = (SEED_DIR / "SCOPE.md").read_text(encoding="utf-8")
    for record in ("SCOPE-dhcp", "SCOPE-sogo", "SCOPE-node-agent-apply"):
        assert record in text, f"SCOPE.md: missing record {record}"
    for marker in ("gap: true", "tier `vm`", "netplan", "unblock"):
        assert marker in text, f"SCOPE.md: expected content {marker!r} missing"


# --------------------------------------------------------------------------
# Follow-up drafts
# --------------------------------------------------------------------------

def test_followups_is_a_draft_and_covers_the_required_items() -> None:
    text = (REPO_ROOT / "tests/e2e/docs/followups.md").read_text(encoding="utf-8")
    assert "DRAFT" in text and "not filed" in text and "user approval" in text
    # (a) deploy-simulation, (b) zero-coverage services, (c) ansible
    # limitation, (d) one-month review; plus (e) todo-21 and (f) vm tier
    for marker in (
        "deploy-simulation",
        "dhcp-service",
        "sogo-service",
        "node-agent apply",
        "ansible-lint",
        "one month",
        "todo 21",
        "OQ2",
    ):
        assert marker in text, f"followups.md: required item {marker!r} missing"


def test_scope_and_followups_are_not_accidental_defect_entries() -> None:
    # only generated defect files live under defects/
    for path in SEED_DIR.glob("*.md"):
        assert path.name == "SCOPE.md", f"unexpected markdown in seed dir: {path.name}"
