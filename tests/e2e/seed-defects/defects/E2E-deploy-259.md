# E2E-deploy-259

- Key: deploy|compose-project-name-and-subnet-parameterized
- Capability: deploy
- Layer: deployment
- Severity: minor
- Status: refixed
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `grep -n 'COMPOSE_PROJECT_NAME\|IPV6_SUBNET' deployments/docker/docker-compose.yml deployments/docker/.env.example`
- Artifacts: (none)

## Expected

Compose project name and IPv6 subnet come from env with prod-identical defaults, so a second stack (e.g. the E2E run) can coexist with production without file edits.

## Observed

Was: hardcoded top-level `name: viswall` and fixed `subnet: fd00:42::/64` — a second viswall compose stack collided with the project name and any existing docker network collided with the subnet. Fixed on this branch by commit aa594cd: `name: ${COMPOSE_PROJECT_NAME:-viswall}` (:1) and `subnet: ${IPV6_SUBNET:-fd00:42::/64}` (:415), both documented in .env.example (lines 29 and 77); the E2E runner generates a per-run project name and rotates overlapping subnets (lib/env_gen.py).

## Evidence

- 2026-12-19T01:31:59+00:00 :: commit aa594cd 'build(compose): parameterize compose base and add E2E override' — name/subnet now env-driven with prod-identical defaults
