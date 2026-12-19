# E2E-deploy-975

- Key: deploy|agent-gateway-url-hardcoded-localhost
- Capability: deploy
- Layer: deployment
- Severity: major
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `grep -n GATEWAY_URL deployments/docker/docker-compose.yml`
- Artifacts: (none)

## Expected

Agent GATEWAY_URL is env-interpolated with a co-location default, so the documented distributed deployment (manager and agents on separate nodes) is configurable without editing the compose file.

## Observed

firewall-service (:248) and vpn-service (:284) hardcode GATEWAY_URL: http://127.0.0.1:8010 — not interpolated from any env var; only node-agent interpolates (${NODE_GATEWAY_URL:-http://127.0.0.1:8010}, :319). The hardcoded loopback assumes manager and agent share one host network namespace, which breaks the README 'Manager and Agent Nodes' topology (agent calls home across the network) and silently differs from the node-agent's configurable default.

## Advisory suggestion (unverified)

Interpolate all three as ${<SERVICE>_GATEWAY_URL:-http://127.0.0.1:8010} for a uniform single-host default.

## Evidence

(none)
