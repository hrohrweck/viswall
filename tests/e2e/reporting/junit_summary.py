"""Turn a run's pytest junit.xml into the run report.

CLI: ``junit_summary.py <run_dir> <junit.xml|none> "<header>"``

Counts outcomes, maps each testcase's file to a manifest capability (and
its tier), and writes ``<run_dir>/report.md`` through
reporting.run_report.write_run_report. Testcases from files no capability
claims (lib tests, reporting tests) are counted in the totals but not in
the surfaces-exercised line.
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(E2E_ROOT))  # script mode: make lib/ and reporting/ importable

from lib.manifest import load_manifest, validate_manifest  # noqa: E402
from reporting.run_report import write_run_report  # noqa: E402


def _file_to_capability() -> dict[str, tuple[str, str]]:
    """Manifest test BASENAME → (capability, tier).

    junit testcase files carry only the module basename (the ``file``
    attr's ``Path.name`` or the classname fallback), so the mapping keys
    are basenames too — subpath entries like ``vm/test_enforcement_*.py``
    or ``docs/test_doc_oracles.py`` then attribute their results to the
    right capability instead of silently missing.
    """
    capabilities = validate_manifest(
        load_manifest(E2E_ROOT / "manifest.yaml"),
        E2E_ROOT,
        E2E_ROOT.parent.parent / "deployments" / "docker" / "docker-compose.yml",
    )
    return {
        Path(test).name: (record.name, record.tier)
        for record in capabilities.values()
        for test in record.tests
    }


def _testcase_file(case: ET.Element) -> str:
    """The testcase's module filename: the file attr, or the classname's
    last component (pytest's junit omits file for unparametrized tests)."""
    if case.get("file"):
        return Path(case.get("file", "")).name
    return case.get("classname", "").split(".")[-1] + ".py"


def summarize(junit: Path | None) -> tuple[str, dict[str, dict[str, int]]]:
    """Render the pytest counts line and the surfaces-exercised mapping."""
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    surfaces: dict[str, dict[str, int]] = {}
    duration = 0.0
    failures: list[str] = []
    if junit is not None and junit.is_file():
        mapping = _file_to_capability()
        for case in ET.parse(junit).getroot().iter("testcase"):
            duration += float(case.get("time", "0"))
            outcome = "passed"
            for tag, key in (
                ("failure", "failed"),
                ("error", "errors"),
                ("skipped", "skipped"),
            ):
                if case.find(tag) is not None:
                    outcome = key
                    break
            counts[outcome] += 1
            if outcome == "failed":
                failures.append(case.get("classname", "") + "::" + case.get("name", ""))
            record = mapping.get(_testcase_file(case))
            if record is not None:
                capability, tier = record
                surfaces.setdefault(capability, {})
                surfaces[capability][tier] = surfaces[capability].get(tier, 0) + 1
    total = sum(counts.values())
    line = (
        f"pytest: {counts['passed']} passed, {counts['failed']} failed, "
        f"{counts['errors']} errors, {counts['skipped']} skipped "
        f"— {total} tests in {duration:.1f}s"
    )
    if failures:
        line += "\nfailed: " + "; ".join(failures[:10])
    return line, surfaces


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: junit_summary.py <run_dir> <junit.xml|none> '<header>'", file=sys.stderr)
        return 2
    run_dir = Path(argv[1])
    junit = Path(argv[2]) if argv[2] != "none" else None
    counts_line, surfaces = summarize(junit)
    report = write_run_report(run_dir, f"{argv[3]}\n\n{counts_line}", surfaces)
    print(f"[e2e] report: {report}")
    print(f"[e2e] {counts_line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
