# E2E-mail-750

- Key: mail|external-mail-volume-must-pre-exist
- Capability: mail
- Layer: deployment
- Severity: minor
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `grep -n -A2 'mail_data:' deployments/docker/docker-compose.yml`
- Artifacts: (none)

## Expected

A fresh-host `docker compose up` (mail profile) provisions every volume it needs; external volumes are opt-in, not required.

## Observed

mail_data is declared `external: true` with `name: ${MAIL_DATA_VOLUME:-viswall_mail_data}` (compose :403-405); mail-service bind-mounts it (:219). Compose refuses to start mail-service until the operator creates that named volume by hand (`docker volume create viswall_mail_data`). The E2E runner works around this by creating and tearing down a per-run external volume (tests/e2e/run_e2e.sh).

## Advisory suggestion (unverified)

Ship a non-external default volume and document the external name as the production override (MAIL_DATA_VOLUME already exists).

## Evidence

(none)
