"""Agent-consumable defect report writer for the viswall E2E suite.

One markdown file per defect under ``<run_dir>/defects/`` (a run dir is
``tests/e2e/runs/<run_id>/``). Plain markdown only: no YAML front-matter,
no renderer dependencies — parseable by an agent (or a human) by eye.

Markdown schema (fields, top to bottom)::

    # E2E-<capability-slug>-<nnn>
    - Key: <capability>|<test node id>       the defect key (identifies the file)
    - Capability: <capability>
    - Layer: <layer>
    - Severity: blocker | major | minor | doc
    - Status: open | known | refixed
    - Stack: <stack id> @ <commit>
    - Repro: `<exact single-test command>`   required; missing repro raises
    - Artifacts: (none) | bullet list of artifact paths

    ## Expected                              what the test asserts
    ## Observed                              what actually happened
    ## Advisory suggestion (unverified)      only when a suggestion is set;
                                             advisory only, never verified
    ## Evidence                              timestamped log/trace excerpts,
                                             one "- <ts> :: <excerpt>" entry
                                             per observation, newest appended

Stable ID derivation: the defect key is ``<capability>|<test_node_id>``
(capability stripped and lowercased, node id stripped). ``nnn`` is
``int(sha256(key).hexdigest(), 16) % 1000`` formatted as three digits —
a plain hash with no shared state, so the same key yields the same ID on
every machine and in every run. ``defect_id()`` returns that canonical
ID; the filename is ``<ID>.md``.

Collision policy: the 3-digit hash gives 1000 slots per capability
within a run directory. If a *different* key hashes to a slot whose file
already exists, the writer linear-probes (+1, wrapping mod 1000) to the
first slot not owned by another key — deterministic given the set of
keys already written, and expected to stay rare (birthday bound). Each
file records its key on the ``Key:`` line, so a key always finds and
updates its own file regardless of probing.

Update semantics: ``write()`` with a key that already has a file in the
run dir UPDATES that file — refreshes the status line and appends
evidence entries not already present — and never creates a duplicate.
Evidence entries without a timestamp are stamped with ``now`` at write
time, so the same excerpt re-observed later appends as a new entry; an
entry already in the file (same timestamp and excerpt) is not duplicated.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

_SLOTS = 1000  # 3-digit ID space per capability, shared within a run dir


class ValidationError(Exception):
    """A defect failed validation (missing repro, bad enum value, ...)."""


class Severity(str, Enum):
    BLOCKER = "blocker"
    MAJOR = "major"
    MINOR = "minor"
    DOC = "doc"


class Status(str, Enum):
    OPEN = "open"
    KNOWN = "known"
    REFIXED = "refixed"


@dataclass(frozen=True)
class Stack:
    """The code under test: stack id (e.g. branch/deployment) + commit."""

    id: str
    commit: str


@dataclass(frozen=True)
class Evidence:
    """A timestamped log/trace excerpt; timestamp stamped at write when absent."""

    excerpt: str
    timestamp: str | None = None


@dataclass(frozen=True)
class Defect:
    """One defect; core fields are frozen, status/evidence change via re-write."""

    capability: str
    layer: str
    severity: Severity | str
    repro: str  # REQUIRED: exact single-test command
    expected: str
    observed: str
    stack: Stack
    test_node_id: str  # canonical pytest node id; half of the defect key
    artifacts: tuple[str, ...] = ()
    suggestion: str | None = None  # advisory only, rendered unverified
    status: Status | str = Status.OPEN
    evidence: tuple[Evidence, ...] = ()

    def __post_init__(self) -> None:
        for name in ("capability", "test_node_id"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValidationError(f"{name} must be a non-empty string")
        if not isinstance(self.repro, str) or not self.repro.strip():
            raise ValidationError(
                "repro is required: the exact single-test command, e.g. "
                "'pytest tests/e2e/test_firewall.py::test_create -v'"
            )
        object.__setattr__(self, "severity", _coerce_enum(self.severity, Severity, "severity"))
        object.__setattr__(self, "status", _coerce_enum(self.status, Status, "status"))
        if not isinstance(self.stack, Stack):
            raise ValidationError("stack must be a Stack(id=..., commit=...)")
        object.__setattr__(self, "artifacts", tuple(self.artifacts))
        object.__setattr__(self, "evidence", tuple(self.evidence))


def _coerce_enum(value, enum_cls, field_name):
    if isinstance(value, enum_cls):
        return value
    try:
        return enum_cls(str(value).strip().lower())
    except ValueError:
        allowed = ", ".join(member.value for member in enum_cls)
        raise ValidationError(f"{field_name}: {value!r} is not one of {allowed}") from None


def defect_key(defect: Defect) -> str:
    """Canonical defect key: ``<capability>|<test_node_id>``."""
    return f"{defect.capability.strip().lower()}|{defect.test_node_id.strip()}"


def defect_id(defect: Defect) -> str:
    """Canonical stable ID ``E2E-<capability-slug>-<nnn>`` (see module docstring)."""
    slug = _slug(defect.capability)
    slot = _slot(defect_key(defect))
    return f"E2E-{slug}-{slot:03d}"


def _slug(capability: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", capability.strip().lower()).strip("-") or "unknown"


def _slot(key: str) -> int:
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest(), 16) % _SLOTS


def write(defect: Defect, run_dir: Path, *, now: datetime | None = None) -> Path:
    """Render the defect to ``<run_dir>/defects/<ID>.md``, update-in-place.

    ``now`` (UTC when naive/None) stamps evidence entries that carry no
    timestamp of their own. Returns the single file for this defect key.
    """
    defects_dir = Path(run_dir) / "defects"
    defects_dir.mkdir(parents=True, exist_ok=True)
    key = defect_key(defect)
    slug = _slug(defect.capability)
    path, id_str = _resolve_path(defects_dir, slug, key, _slot(key))
    existing = _parse_evidence(path.read_text(encoding="utf-8")) if path.exists() else []
    merged = existing + [pair for pair in _stamped_pairs(defect, now) if pair not in existing]
    path.write_text(_render(defect, id_str, merged), encoding="utf-8")
    return path


def _resolve_path(defects_dir: Path, slug: str, key: str, base_slot: int) -> tuple[Path, str]:
    """Find this key's file, or linear-probe to the first free ID slot."""
    owned: dict[str, str] = {}
    for path in sorted(defects_dir.glob("*.md")):
        file_key = _file_key(path)
        if file_key is not None:
            owned[path.stem] = file_key
    slot = base_slot
    for _ in range(_SLOTS):
        id_str = f"E2E-{slug}-{slot:03d}"
        owner = owned.get(id_str)
        if owner is None or owner == key:
            return defects_dir / f"{id_str}.md", id_str
        slot = (slot + 1) % _SLOTS
    raise ValidationError(
        f"no free ID slot for capability {slug!r}: all {_SLOTS} slots are taken"
    )


def _file_key(path: Path) -> str | None:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("- Key: "):
            return line[len("- Key: ") :]
    return None


def _stamped_pairs(defect: Defect, now: datetime | None) -> list[tuple[str, str]]:
    stamp = _iso(now)
    return [(entry.timestamp or stamp, entry.excerpt) for entry in defect.evidence]


def _iso(now: datetime | None) -> str:
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def _render(defect: Defect, id_str: str, evidence: list[tuple[str, str]]) -> str:
    lines = [
        f"# {id_str}",
        "",
        f"- Key: {defect_key(defect)}",
        f"- Capability: {defect.capability.strip()}",
        f"- Layer: {defect.layer.strip()}",
        f"- Severity: {defect.severity.value}",
        f"- Status: {defect.status.value}",
        f"- Stack: {defect.stack.id} @ {defect.stack.commit}",
        f"- Repro: `{defect.repro.strip()}`",
    ]
    if defect.artifacts:
        lines.append("- Artifacts:")
        lines.extend(f"  - {artifact}" for artifact in defect.artifacts)
    else:
        lines.append("- Artifacts: (none)")
    lines.extend(
        [
            "",
            "## Expected",
            "",
            defect.expected.strip(),
            "",
            "## Observed",
            "",
            defect.observed.strip(),
        ]
    )
    if defect.suggestion and defect.suggestion.strip():
        lines.extend(["", "## Advisory suggestion (unverified)", "", defect.suggestion.strip()])
    lines.extend(["", "## Evidence", ""])
    lines.extend(_render_evidence(evidence))
    return "\n".join(lines) + "\n"


def _render_evidence(entries: list[tuple[str, str]]) -> list[str]:
    if not entries:
        return ["(none)"]
    lines: list[str] = []
    for timestamp, excerpt in entries:
        body = excerpt.strip().splitlines()
        lines.append(f"- {timestamp} :: {body[0]}")
        lines.extend(f"  {rest}" for rest in body[1:])
    return lines


def _parse_evidence(text: str) -> list[tuple[str, str]]:
    """Parse the ``## Evidence`` section back into (timestamp, excerpt) pairs."""
    entries: list[tuple[str, str]] = []
    current: tuple[str, list[str]] | None = None
    in_evidence = False
    for line in text.splitlines():
        if line.strip() == "## Evidence":
            in_evidence = True
            continue
        if not in_evidence:
            continue
        if line.startswith("- ") and " :: " in line:
            if current is not None:
                entries.append((current[0], "\n".join(current[1])))
            timestamp, _, rest = line[2:].partition(" :: ")
            current = (timestamp, [rest])
        elif line.startswith("  ") and current is not None:
            current[1].append(line[2:])
        elif line.strip() and current is not None:
            entries.append((current[0], "\n".join(current[1])))
            current = None
    if current is not None:
        entries.append((current[0], "\n".join(current[1])))
    return entries
