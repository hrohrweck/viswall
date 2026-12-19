# E2E-web-630

- Key: web|compose-nginx-host-nginx-parity-gap
- Capability: web
- Layer: deployment
- Severity: minor
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `grep -n profiles deployments/docker/docker-compose.yml`
- Artifacts: (none)

## Expected

The E2E web lane and production terminate TLS on the same nginx configuration, or the gap is recorded and owned.

## Observed

Production (viswall.webmasters.co.at) terminates TLS on a HOST nginx; the compose nginx is profile 'disabled' (:90) and is what the E2E lane drives. Host nginx specifics — Let's Encrypt/certbot issuance and renewal, rate limits, security headers, the /sogo proxy, dual-stack listens — are untested by E2E (the lane parks the sogo upstream on loopback). Recorded deliberately in tests/e2e/docs/web-parity.md ('NOT covered — record, do not silently accept'); host-level checks belong in tests/post_deploy/.

## Evidence

(none)
