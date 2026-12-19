"""Execution guard for commands the viswall documentation shows.

The oracle lane never executes doc commands; when anything ever does,
this is the only path: assert_command_allowed() / run_allowlisted_command()
raise (never skip) on destructive or non-allowlisted commands, and
refuse to execute outside a disposable stack environment (both
E2E_API_URL and E2E_RUN_DIR must be set — a docs-only runner run sets
only E2E_RUN_DIR and can therefore execute nothing either).

The detection rule required of the docs themselves: find_unwarned_
destructive_ops() reports a doc that presents a destructive operation
(destructive_in_docs in allowlist.yaml) in a fenced block without a
disposable-environment warning (warning_keywords) in its section —
that doc is itself a defect.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import yaml

import scan
from scan import Finding

ALLOWLIST_PATH = Path(__file__).resolve().parent / "allowlist.yaml"
REPO_ROOT = Path(__file__).resolve().parents[3]


class AllowlistError(Exception):
    """Base class for guard refusals."""


class DestructiveCommandError(AllowlistError):
    """A command on the never-execute list (or its pattern)."""


class CommandNotAllowedError(AllowlistError):
    """A command that is not on the allowlist."""


class DisposableStackRequiredError(AllowlistError):
    """No disposable stack environment (E2E_API_URL/E2E_RUN_DIR missing)."""


@dataclass(frozen=True)
class Allowlist:
    allow: tuple[tuple[str, ...], ...]
    never_execute: tuple[re.Pattern, ...]
    destructive_in_docs: tuple[re.Pattern, ...]
    warning_keywords: tuple[str, ...]


def load_allowlist(path: Path = ALLOWLIST_PATH) -> Allowlist:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Allowlist(
        allow=tuple(tuple(entry) for entry in data.get("allow", [])),
        never_execute=tuple(
            re.compile(pattern) for pattern in data.get("never_execute", [])
        ),
        destructive_in_docs=tuple(
            re.compile(pattern) for pattern in data.get("destructive_in_docs", [])
        ),
        warning_keywords=tuple(
            keyword.lower() for keyword in data.get("warning_keywords", [])
        ),
    )


def is_destructive(cmd: str, allowlist: Allowlist | None = None) -> bool:
    """True when the command matches a never-execute pattern."""
    rules = allowlist or load_allowlist()
    return any(pattern.search(cmd) for pattern in rules.never_execute)


def assert_command_allowed(cmd: str, allowlist: Allowlist | None = None) -> list[str]:
    """Return the command's tokens, or raise: destructive and unknown
    commands are refused — the guard never executes them."""
    rules = allowlist or load_allowlist()
    if is_destructive(cmd, rules):
        raise DestructiveCommandError(f"refusing destructive command: {cmd}")
    tokens = shlex.split(cmd)
    if not any(
        tuple(tokens[: len(entry)]) == entry for entry in rules.allow
    ):
        raise CommandNotAllowedError(
            f"command is not on the documentation allowlist: {cmd}"
        )
    return tokens


def run_allowlisted_command(
    cmd: str, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Execute an allowlisted doc command — only in a disposable stack.

    Raises DisposableStackRequiredError when E2E_API_URL or E2E_RUN_DIR
    is missing from the environment (docs-only/offline runs never
    execute anything); raises on destructive or non-allowlisted commands.
    """
    tokens = assert_command_allowed(cmd)
    effective = os.environ if env is None else env
    missing = [name for name in ("E2E_API_URL", "E2E_RUN_DIR") if not effective.get(name)]
    if missing:
        raise DisposableStackRequiredError(
            "refusing to execute outside a disposable stack environment "
            f"(missing: {', '.join(missing)})"
        )
    return subprocess.run(
        tokens,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def find_unwarned_destructive_ops(docs: dict[str, str]) -> list[Finding]:
    """Destructive doc commands whose section lacks a safety warning."""
    rules = load_allowlist()
    findings: list[Finding] = []
    for doc, text in sorted(docs.items()):
        for lineno, content in scan.fenced_lines(text):
            for line in content.split("\n"):
                line = line.strip()
                if not line or not any(
                    pattern.search(line) for pattern in rules.destructive_in_docs
                ):
                    continue
                section = scan.section_of(text, lineno)
                if any(keyword in section.lower() for keyword in rules.warning_keywords):
                    continue
                findings.append(
                    Finding(
                        rule="destructive-without-warning",
                        doc=doc,
                        line=lineno,
                        message=(
                            f"doc presents destructive command '{line}' without a "
                            f"disposable-environment warning in its section"
                        ),
                    )
                )
    return findings
