# E2E-dns-089

- Key: dns|dns-publish-addr-defaults-to-production-ip
- Capability: dns
- Layer: deployment
- Severity: major
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `grep -n DNS_PUBLISH_ADDR deployments/docker/docker-compose.yml deployments/docker/.env.example`
- Artifacts: (none)

## Expected

dns-service binds 53/udp+tcp on an address that works on any host by default; a production-specific IP must be opt-in.

## Observed

Ports default to the production host's public IP: '${DNS_PUBLISH_ADDR:-46.4.63.216}:53:53/udp' and '.../tcp' (compose :347-348), and .env.example ships DNS_PUBLISH_ADDR=46.4.63.216 (:66). On any other host `docker compose up dns-service` fails: the address is not assigned to the host, so the bind is refused.

## Advisory suggestion (unverified)

Default DNS_PUBLISH_ADDR to 0.0.0.0 and keep the production IP in .env only.

## Evidence

(none)
