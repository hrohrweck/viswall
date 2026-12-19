# E2E-web-667

- Key: web|nginx-upstream-port-and-api-prefix
- Capability: web
- Layer: deployment
- Severity: blocker
- Status: refixed
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/test_web_playwright.py -q`
- Artifacts: (none)

## Expected

The compose nginx proxies the SPA upstream to the port web-ui actually listens on, and keeps the /api prefix the SPA's requests carry.

## Observed

Was (two defects, one file, found by the web lane — see tests/e2e/docs/web-parity.md 'Defects found by wiring this lane'):
1. upstream web_ui pointed at web-ui:3000 while the web-ui container nginx listens on 80 (web-ui/nginx.conf, Dockerfile EXPOSE 80) — https:// 502'd on every page load.
2. location /api/ used proxy_pass with a trailing slash, which strips the /api prefix the SPA expects — API calls 404'd.
Fixed in commit 690ed08 ('fix(nginx): proxy web_ui to port 80 and keep the /api prefix', nginx.conf.template).

## Evidence

- 2026-12-19T01:31:59+00:00 :: commit 690ed08 'fix(nginx): proxy web_ui to port 80 and keep the /api prefix' — upstream web-ui:80, proxy_pass without prefix-stripping slash
