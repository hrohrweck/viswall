# E2E-deploy-326

- Key: deploy|compose-up-starts-privileged-agents
- Capability: deploy
- Layer: deployment
- Severity: major
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `docker compose -f deployments/docker/docker-compose.yml config --services`
- Artifacts: (none)

## Expected

A plain `docker compose up -d` boots only the manager stack; privileged host-mutating agents start only when explicitly named or profile-gated.

## Observed

firewall-service (:239), vpn-service (:276), node-agent (:304) and dns-service (:330) carry no `profiles:` key, so plain `up` starts all of them — each with privileged: true / network_mode: host (firewall, vpn, node-agent additionally pid: host per AGENTS.md: they mutate host netfilter, WireGuard config, systemd units and netplan). Only mail-service (profile 'mail', :195) and nginx (profile 'disabled', :90) are gated. The E2E runner works around this by booting an explicit service list and pinning 'no bare compose up' in lib/test_runner_contract.py — a fresh-host user following the README Quick Start gets host-mutating agents by default.

## Advisory suggestion (unverified)

Gate the privileged agents behind compose profiles (like mail-service) so a plain `up` stays manager-only; document the profile names where the agents are described.

## Evidence

(none)
