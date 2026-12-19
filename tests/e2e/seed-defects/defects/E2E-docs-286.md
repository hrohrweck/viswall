# E2E-docs-286

- Key: docs|tests/e2e/docs/test_doc_oracles.py::test_env_documentation_matches_stack_truth
- Capability: docs
- Layer: documentation
- Severity: doc
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/docs/test_doc_oracles.py::test_env_documentation_matches_stack_truth -q`
- Artifacts:
  - tests/e2e/runs/docs/docs-findings/test_env_documentation_matches_stack_truth.json

## Expected

Every environment variable documented in README.md, AGENTS.md and deployments/docker/.env.example matches the shipped stack: *_PORT sample values equal the code defaults, every documented variable is referenced by docker-compose.yml or service code, and every compose-required variable is documented in .env.example.

## Observed

- deployments/docker/.env.example:54: documents VPN_AGENT_PORT=8082 but the service code default is VPN_AGENT_PORT=8083 (os.getenv) — the sample points at the wrong port
- README.md:99: documents ACME_EMAIL but neither .env.example, docker-compose.yml nor service code references it

## Advisory suggestion (unverified)

Align .env.example port samples with the service code defaults and drop or fix documented variables the stack never reads.

## Evidence

- 2026-12-19T01:32:51+00:00 :: deployments/docker/.env.example:54: VPN_AGENT_PORT=8082 vs code default 8083; README.md:99: ACME_EMAIL unreferenced
