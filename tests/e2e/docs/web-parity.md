# Web E2E parity note (OQ3 — real-stack browser lane)

- Decision (OQ3, user-approved): the browser lane drives the REAL composed
  stack through the repo's compose nginx (`deployments/docker/nginx/`),
  with the per-run pinned self-signed cert (`ignoreHTTPSErrors` scoped to
  the fullstack Playwright project only), NOT the direct web-ui host port.
- Lane: `web-ui/e2e/playwright.fullstack.config.ts` + `web-ui/e2e/fullstack/`
  specs, executed by `tests/e2e/test_web_playwright.py` via
  `make e2e CAPABILITIES=web` (and the smoke `make e2e`).

## Covered by the compose-nginx lane

| Surface | How it is exercised |
|---|---|
| TLS termination + trust model | Browser + Playwright request context hit `E2E_HTTPS_URL` with the run cert (`ignoreHTTPSErrors`, scoped to this project). |
| `/api/v1` rewrite | Login POST, seed API calls, and the SPA's own axios traffic all go through the nginx `location /api/` to the api-gateway. |
| SPA routing | Deep links (`/instances`, `/firewall`) proxy to the web-ui container nginx and fall back to `index.html` (`try_files`); in-app sidebar navigation covers client-side routing. |
| web-ui upstream wiring | The `upstream web_ui` port is live traffic, not a config render check. |

## NOT covered (parity gap — record, do not silently accept)

Production (`viswall.webmasters.co.at`) terminates TLS on the **host**
nginx in front of the compose stack; E2E terminates on the **container**
nginx from `deployments/docker/nginx/nginx.conf.template`. This lane
therefore does not cover the host nginx configuration itself:
Let's Encrypt/certbot issuance and renewal, the host's rate-limit and
security-header set, the `/sogo` proxy to a real SOGo container (E2E parks
the `sogo` upstream on loopback — it would 502), and host-level
`listen`/dual-stack specifics. Where those behaviors matter, they need
their own post-deploy checks against the real host (tests/post_deploy/).

## Defects found by wiring this lane (T18 seeds them)

The compose nginx had never carried real browser traffic; both defects
were invisible until this lane drove it:

1. `upstream web_ui { server web-ui:3000; }` — the web-ui container's
   nginx listens on **80** (`web-ui/nginx.conf`, Dockerfile `EXPOSE 80`),
   so `https://…/` 502'd. Fixed to `web-ui:80`.
2. `location /api/ { proxy_pass http://api_gateway/; }` — the trailing
   slash strips the `/api/` prefix, so `/api/v1/auth/login` reached the
   gateway as `/v1/auth/login` and 404'd (the gateway mounts routers at
   `/api/v1/...`). Fixed by dropping the URI part
   (`proxy_pass http://api_gateway;`), which passes the request URI
   unchanged — the same behavior as the web-ui container's own
   `/api/` proxy.
