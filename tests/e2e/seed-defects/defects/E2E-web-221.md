# E2E-web-221

- Key: web|nginx-entrypoint-envsubst-blanks-nginx-vars
- Capability: web
- Layer: deployment
- Severity: major
- Status: refixed
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/test_web_playwright.py -q`
- Artifacts: (none)

## Expected

The nginx entrypoint renders only the template placeholders; nginx runtime variables ($host, $http_upgrade, $uri, $args) pass through envsubst untouched.

## Observed

Was: unfiltered `envsubst` rewrote ALL $vars in nginx.conf.template, blanking nginx runtime variables such as $host/$http_upgrade in proxy_set_header lines — wrong Host header on every proxied request and dead WebSocket upgrades. Detected by the real-stack web lane; fixed in commit 8c407d7 ('fix(nginx): restrict envsubst to template placeholders', deployments/docker/nginx/entrypoint.sh).

## Evidence

- 2026-12-19T01:31:59+00:00 :: commit 8c407d7 'fix(nginx): restrict envsubst to template placeholders' — envsubst limited to the explicit placeholder list
