# E2E-docs-735

- Key: docs|tests/e2e/docs/test_doc_oracles.py::test_tested_flows_are_documented_with_valid_commands
- Capability: docs
- Layer: documentation
- Severity: doc
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/docs/test_doc_oracles.py::test_tested_flows_are_documented_with_valid_commands -q`
- Artifacts:
  - tests/e2e/runs/docs/docs-findings/test_tested_flows_are_documented_with_valid_commands.json

## Expected

Every capability exercised by the E2E suite (manifest.yaml) is documented in the in-scope docs, and compose-editing instructions ('uncomment the X block') match the actual deployments/docker/docker-compose.yml.

## Observed

- README.md:200: instructs to uncomment 'mail-service' but the compose file already defines it (:194) — it is enabled (profile 'mail'), not commented out
- README.md:224: instructs to uncomment 'dns-service' but the compose file already defines it (:330) — it is enabled, not commented out

## Advisory suggestion (unverified)

Replace the stale 'uncomment' instructions with the profile-based start commands the compose file actually uses.

## Evidence

- 2026-12-19T01:32:51+00:00 :: README.md:200 stale 'uncomment mail-service'; README.md:224 stale 'uncomment dns-service' — both services are defined in docker-compose.yml
