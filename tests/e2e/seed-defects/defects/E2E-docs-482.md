# E2E-docs-482

- Key: docs|tests/e2e/docs/test_doc_oracles.py::test_documented_destructive_ops_carry_warnings
- Capability: docs
- Layer: documentation
- Severity: doc
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/docs/test_doc_oracles.py::test_documented_destructive_ops_carry_warnings -q`
- Artifacts:
  - tests/e2e/runs/docs/docs-findings/test_documented_destructive_ops_carry_warnings.json

## Expected

Every destructive command presented in the in-scope docs carries a disposable-environment warning (backup, snapshot, maintenance window, test/staging/VM) in its section.

## Observed

- AGENTS.md:100: presents destructive command 'python -m alembic downgrade -1' without a disposable-environment warning in its section

## Advisory suggestion (unverified)

Add a warning next to the bare `alembic downgrade -1` snippet naming the environments it is safe to run against.

## Evidence

- 2026-12-19T01:32:51+00:00 :: AGENTS.md:100: 'python -m alembic downgrade -1' presented without a disposable-environment warning
