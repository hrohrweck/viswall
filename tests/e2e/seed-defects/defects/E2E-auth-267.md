# E2E-auth-267

- Key: auth|instances-create-ignored-requested-api-key
- Capability: auth
- Layer: api
- Severity: major
- Status: refixed
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/test_auth_bootstrap.py::test_instance_1_exists_with_the_chosen_api_key -q`
- Artifacts: (none)

## Expected

POST /instances honors InstanceCreate.api_key: the instance is created with the key the caller requested, which the bootstrap handshake then verifies via GET /instances/1/api-key.

## Observed

Was: routers/instances.py ignored the client-supplied api_key on create, so the bootstrap handshake's chosen key never landed on the instance and agent enrollment with that key broke. Detected by the E2E bootstrap lane; fixed in commit d5d0d37 ('fix(instances): honor the documented api_key on instance creation', services/api-gateway/routers/instances.py).

## Evidence

- 2026-12-19T01:31:59+00:00 :: commit d5d0d37 'fix(instances): honor the documented api_key on instance creation' — routers/instances.py, +5/-2
