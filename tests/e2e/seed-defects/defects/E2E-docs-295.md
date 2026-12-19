# E2E-docs-295

- Key: docs|tests/e2e/docs/test_doc_oracles.py::test_doc_claims_match_source_of_truth
- Capability: docs
- Layer: documentation
- Severity: doc
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/docs/test_doc_oracles.py::test_doc_claims_match_source_of_truth -q`
- Artifacts:
  - tests/e2e/runs/docs/docs-findings/test_doc_claims_match_source_of_truth.json

## Expected

Endpoints, CLI commands and API-server claims in the in-scope docs match the gateway/agent routes and the viswall CLI command tree.

## Observed

- gap_analysis.md:15: claims mail-service has no API server, but services/mail-service/mail_agent.py defines a FastAPI app
- gap_analysis.md:28: same stale claim
- gap_analysis.md:35: same stale claim

## Advisory suggestion (unverified)

Update gap_analysis.md: the mail agent now serves a FastAPI app with GET /stats, /health, /logs and POST /reload, /classify, /dkim/install.

## Evidence

- 2026-12-19T01:32:51+00:00 :: gap_analysis.md:15/28/35: stale 'no API server' claim about mail-service — mail_agent.py defines a FastAPI app
