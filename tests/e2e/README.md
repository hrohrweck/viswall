# Viswall E2E test suite

Capability-driven end-to-end tests for the viswall appliance. The suite
runs in its own virtualenv with exactly three dependencies: `pytest`,
`pyyaml`, `httpx`.

## Layout

| Path | Purpose |
|---|---|
| `run_e2e.sh` | The runner harness behind `make e2e` (see below) |
| `manifest.yaml` | Capability records: services, test files, surfaces, tier, notes |
| `lib/manifest.py` | Manifest loader and validator (typed errors) |
| `lib/run_config.py` | CAPABILITIES → service list + pytest selection (runner decision owner) |
| `lib/bootstrap.py` | Auth bootstrap + agent key handshake (login, instance-1, agent_endpoints, heartbeat) |
| `lib/test_bootstrap.py` | Offline unit + fail-loud contract tests for `lib/bootstrap.py` |
| `lib/api_contract.py` | API contract test helpers (dead agent endpoints, deadline polling, Redis RESP flush) |
| `lib/migration_check.py` | Alembic upgrade/downgrade + model/migration zero-diff helper (reused by CI) |
| `lib/env_gen.py` | Per-run env: project name, unique subnets, throwaway credentials |
| `lib/test_runner_contract.py` | Contract tests pinning the runner (no bare compose `up`, plan, env) |
| `lib/test_manifest.py` | Tests for the loader itself |
| `pytest.ini` | Registers one marker per capability plus tier markers `container`, `vm`, `docs` and `contract` |
| `conftest.py` | `--capabilities` collection filter + session fixtures (`bootstrap`, `api_client`) |
| `test_auth_bootstrap.py` | Auth bootstrap handshake tests (stack-backed, capability `auth`) |
| `test_api_<capability>.py` | Per-capability API contract tests (firewall, nat, dns, mail, vpn, qos, metrics) |
| `test_sdk_live.py` | Live Python SDK create/list cycle (capability `cli`) |
| `test_cli_live.py` | Live CLI invocations: login, list, create, auth failure (capability `cli`) |
| `test_web_playwright.py` | Runs the real-stack Playwright project through compose nginx (capability `web`) |
| `test_bootstrap_migrations.py` | alembic-from-empty first boot + model/migration zero-diff drift check |
| `test_degradation.py` | Degradation contracts: unreachable node agent → 503, Redis kill + recovery |
| `test_dhcp_placeholder.py` | The remaining placeholder — dhcp is a scope gap (no runtime) |
| `docs/` | Doc-weakness oracles (3 capped), command allowlist, parity notes |
| `reporting/run_report.py` | `<run_dir>/report.md` writer (summary + surfaces-exercised line) |
| `reporting/junit_summary.py` | junit.xml → run report (counts + surfaces by capability/tier) |
| `reporting/defect_writer.py` | Per-defect markdown with stable IDs (see its module docstring) |
| `fixtures/fake_ollama/` | Deterministic Ollama stub (api-gateway classification target) |
| `runs/` | Scratch output of runs (gitignored) |

Every capability is one pytest marker. `test_dhcp_placeholder.py` exists
only so collection and validation stay consistent: **dhcp is a scope
gap**, the `dhcp-service` is commented out of
`deployments/docker/docker-compose.yml` and has no runtime (recorded in
`manifest.yaml` with `gap: true`, not a defect).

## The runner: `make e2e`

```bash
make e2e                      # smoke: default container-tier stack + `-m container`
make e2e CAPABILITIES=auth,dns
make e2e CAPABILITIES=docs    # docs-only: no stack is booted
make e2e E2E_PLAN=1           # dry run: print the resolved config, start nothing
make e2e E2E_IMAGE_SOURCE=ghcr
```

(`tests/e2e/run_e2e.sh [--plan]` is the same thing directly; make exports
command-line and environment variables to the recipe.)

One run: a unique compose project `vw-e2e-<run_id>` is created with
per-run bridge subnets (`VISWALL_V4_SUBNET` / `IPV6_SUBNET`, rotated if
they overlap an existing docker network) and generated throwaway values
for every `:?` variable the compose files require. Host ports that are
already busy on the machine are remapped per run and printed — the
runner never fights a stack that is already running. A self-signed
throwaway cert (SAN = run DOMAIN, localhost, 127.0.0.1) is mounted into
nginx; the api-gateway's LLM classification is wired to the
deterministic `fake-ollama` by service name
(`deployments/docker/docker-compose.e2e.yml`).

The stack boots from an EXPLICIT service list
(`up -d --build postgres redis api-gateway fake-ollama web-ui nginx` for
smoke) — a bare compose `up` is never used anywhere under `tests/e2e/`
(pinned by `lib/test_runner_contract.py`), because it would also start
the privileged host-network agents (`firewall-service`, `vpn-service`,
`node-agent`) and `ollama`/`ollama-pull`. nginx's `disabled` profile and
mail-service's `mail` profile are handled by naming the services
explicitly. vm-tier capabilities (`firewall`, `nat`, `vpn`, `qos`,
`dhcp`) are refused with a named error — this runner boots the container
tier only (see `docs/vm-tier-feasibility.md`).

Health is gated by bounded polling (default deadline 240s, 2s interval,
no fixed sleeps): postgres `pg_isready`, redis `redis-cli ping`,
fake-ollama `GET /health`, api-gateway `GET /health`, web-ui HTTP 200,
nginx HTTPS `/health` via the run cert (`curl -k`), Prometheus `/-/ready`,
Grafana `/api/health`; other services gate on running state. A timed-out
gate fails the run and stores the tail of every service log under
`runs/<run_id>/logs/`.

`CAPABILITIES=mail` additionally creates (and tears down) the per-run
external `mail_data` volume and provides the throwaway
`fullchain.pem`/`privkey.pem` the mail-service bind-mounts.

### Image sources

- `E2E_IMAGE_SOURCE=source` (default): `docker compose up -d --build` —
  images are built from the working tree. First build takes minutes;
  later runs reuse the docker build cache.
- `E2E_IMAGE_SOURCE=ghcr` (documented branch): the per-run override sets
  `image: ghcr.io/hrohrweck/viswall/{api-gateway,web-ui}:$E2E_IMAGE_TAG`
  (default tag `main`, `sha-<short7>` from Jenkins also valid), pulls
  them first (fails with a named error if the registry needs a login),
  and still builds `nginx`/`fake-ollama` from source. Needs a public
  registry or a prior `docker login ghcr.io`.

### Teardown guarantee

An EXIT/INT/TERM trap runs
`docker compose --profile disabled --profile mail down -v --remove-orphans --rmi local`
(profiles matter: `down` ignores profiled services otherwise), removes
the per-run mail volume and the throwaway certs, then audits that zero
containers, networks and volumes with the run's compose project label
remain — a dirty teardown turns a green run red. The run dir
(`runs/<run_id>/`) keeps `report.md`, `junit.xml`, `console.log`,
`env` (throwaway credentials), `override.yml` and captured logs.

## E2E_* environment contract (for test authors, T7–T13)

`run_e2e.sh` exports these to pytest; tests never hardcode URLs or
credentials:

| Variable | Value |
|---|---|
| `E2E_BASE_URL` | api-gateway root, e.g. `http://127.0.0.1:37249` (`/health` lives here) |
| `E2E_API_URL` | REST root: `$E2E_BASE_URL/api/v1` |
| `E2E_WEB_URL` | web-ui direct origin (HTTP) — only when `web-ui` is booted (smoke; capabilities listing it) |
| `E2E_HTTPS_URL` | nginx origin (HTTPS, self-signed run cert — disable TLS verification) — only when `nginx` is booted |
| `E2E_ADMIN_USERNAME` / `E2E_ADMIN_PASSWORD` / `E2E_ADMIN_EMAIL` | first-boot superadmin (api-gateway bootstrap; fresh per run) |
| `E2E_RUN_DIR` | absolute run dir (artifacts go here) |
| `E2E_STACK_ID` / `E2E_COMMIT` | compose project name / working-tree commit |
| `E2E_DOMAIN` | the run's throwaway DOMAIN (matches the cert SAN) |
| `E2E_IMAGE_SOURCE` | `source` or `ghcr` |
| `E2E_DB_URL` / `E2E_REDIS_URL` | direct asyncpg / redis URLs on the run's remapped host ports |
| `E2E_PORT_API`, `E2E_PORT_WEB`, `E2E_PORT_HTTPS`, `E2E_PORT_POSTGRES`, `E2E_PORT_REDIS`, `E2E_PORT_HTTP`, `E2E_PORT_SOGO`, `E2E_PORT_PROMETHEUS`, `E2E_PORT_GRAFANA`, `E2E_PORT_SMTP`… | every host port the stack published this run |

Only docs-only runs boot no stack — those variables are unset there.

Other runner variables: `E2E_BOOT_TIMEOUT` (seconds, default 240),
`E2E_PORT_*` (pin a host port; busy + pinned = named failure), and the
pytest selection itself (`-m container` for smoke, `--capabilities …`
otherwise). The exit code of `make e2e` is the pytest exit code.

## Setup

```bash
/usr/bin/python3.12 -m venv tests/e2e/.venv
tests/e2e/.venv/bin/pip install pytest pyyaml httpx
```

## Running (without the runner)

```bash
# Everything (manifest loader + runner contract + bootstrap units)
tests/e2e/.venv/bin/python -m pytest tests/e2e

# One capability
tests/e2e/.venv/bin/python -m pytest tests/e2e -m firewall
tests/e2e/.venv/bin/python -m pytest tests/e2e --capabilities firewall,dhcp

# By tier
tests/e2e/.venv/bin/python -m pytest tests/e2e -m vm
```

`--capabilities` (conftest) filters collection by capability markers and
rejects unknown capability names; `-m` is stock pytest marker filtering.
Container-tier tests need the stack — use `make e2e` for those.

### Offline vs stack-backed (fail loud, never skip)

Stack-backed tests (the `container` tier marker) raise `BootstrapError`
at fixture setup when the `E2E_*` environment is missing — they never
`pytest.skip`. A plain `pytest tests/e2e` therefore goes red without a
stack on purpose: a broken runner environment must abort the run, not
silently vanish it (the creds-absent skip in `tests/post_deploy/smoke.py`
is the anti-pattern). To run the offline suite green:

```bash
tests/e2e/.venv/bin/python -m pytest tests/e2e -q -m "not container"
```

The runner always selects the stack tests (`-m container` for smoke,
`--capabilities …` otherwise) and always exports the full `E2E_*`
contract, so nothing is ever deselected inside `make e2e`.

## Bootstrap API and session fixtures (lib/bootstrap.py)

The handshake every capability suite builds on, in order (routes are
gateway-relative under `E2E_API_URL`):

1. `bootstrap_admin(api_url, username, password, email=None)` —
   `POST /auth/login` with the first-boot admin the api-gateway created
   from `ADMIN_USERNAME`/`ADMIN_PASSWORD` (users-table-empty gate);
   returns the JWT. Empty/missing credentials or a rejected login raise
   `BootstrapError` naming the `E2E_ADMIN_*` variable.
2. `ensure_instance(api_url, token, api_key, *, name, hostname,
   capabilities)` — `GET /instances`; empty → `POST /instances` with the
   chosen `api_key` (lands as id 1, the id the compose agents hardcode
   via `INSTANCE_ID`), confirmed via `GET /instances/1/api-key`. Exactly
   one pre-existing instance with id 1 and the SAME key is reused;
   mismatch or extra instances raise `BootstrapError`.
3. `set_agent_endpoints(api_url, token, instance_id, endpoints)` —
   `PATCH /instances/{id}` with `config.agent_endpoints` (merged over the
   current config), verified by `GET /instances/{id}`.
4. `wait_for_heartbeat(api_url, token, instance_id, api_key)` —
   `POST /instances/{id}/heartbeat` with the api_key in the body (agent
   handshake, no JWT), then bounded polling until status flips to
   `active` and `last_seen` advances. No fixed sleeps.
5. `bootstrap(env=None)` — the convenience wrapper reading the `E2E_*`
   contract (defaults to `os.environ`); missing `E2E_API_URL` /
   `E2E_ADMIN_USERNAME` / `E2E_ADMIN_PASSWORD` raise `BootstrapError`
   naming the variable. Returns a `BootstrapSession`
   (api_url, token, instance, api_key).

The instance api_key resolves as `E2E_INSTANCE_API_KEY` if exported,
else `INSTANCE_API_KEY` from the run env file `$E2E_RUN_DIR/env` (the
value the compose agents interpolate, so booted agents and instance 1
share one key), else a generated throwaway `vis_e2e_*`.

Session fixtures (conftest.py), for T8–T13:

- `bootstrap` — one `BootstrapSession` per run (the full handshake above).
- `api_client` — `httpx.Client` on `E2E_API_URL` with the admin Bearer
  token attached; use gateway-relative paths:
  `api_client.get("/instances")`.

## Manifest validation

`tests/e2e/.venv/bin/python -m pytest tests/e2e/lib/test_manifest.py`
validates the real manifest on every run: unknown capability names,
references to services missing from the compose file, and test files that
do not exist all fail with named errors
(`ManifestCapabilityError`, `ManifestServiceError`,
`ManifestTestFileError`).
