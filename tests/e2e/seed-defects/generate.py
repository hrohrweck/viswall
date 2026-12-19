# allow: SIZE_OK — this file is one data table: the seed defect records the
# E2E work surfaced. Splitting it would scatter the registry the offline
# checker (docs/test_seed_records.py) pins.
"""Seed the committed defect record for the E2E work (branch Automatic-testing).

Regenerates ``tests/e2e/seed-defects/defects/E2E-*.md`` through
``reporting/defect_writer.write()`` — the same agent-consumable markdown the
run lanes emit, so IDs are stable (``E2E-<capability>-<nnn>`` = hash of the
defect key) and re-running is idempotent (update-in-place, never duplicate).

Layout: the seed directory is passed as the writer's ``run_dir``, so the
entries live at ``tests/e2e/seed-defects/defects/``. All evidence carries
frozen timestamps copied from the originating run artifacts, which is what
makes a re-run byte-identical.

Run it from the repo root:

    tests/e2e/.venv/bin/python tests/e2e/seed-defects/generate.py

The doc-capability entries reuse the exact keys/IDs the docs oracle lane
emits (docs/defects.py — E2E-docs-286/295/482/735); they are frozen copies,
not re-detections.
"""
from __future__ import annotations

import sys
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = E2E_ROOT.parent
sys.path.insert(0, str(E2E_ROOT))

from reporting.defect_writer import Defect, Evidence, Stack, write  # noqa: E402

SEED_DIR = Path(__file__).resolve().parent
STACK = Stack(id="hrohrweck/Automatic-testing", commit="98441a0")

# Frozen timestamps copied from the originating runs (idempotency: a stable
# stamp means re-running never appends a duplicate evidence line).
T_DEPLOY = "2026-12-19T01:31:59+00:00"
T_DOCS = "2026-12-19T01:32:51+00:00"


def _defects() -> list[Defect]:
    return [
        # ------------------------------------------------------------------
        # OPEN / KNOWN product defects (still in the repo)
        # ------------------------------------------------------------------
        Defect(
            capability="deploy",
            layer="migrations",
            severity="blocker",
            repro=(
                "tests/e2e/.venv/bin/python -m pytest "
                "tests/e2e/test_bootstrap_migrations.py::test_model_migration_zero_diff -q"
            ),
            expected=(
                "`alembic check` against the live database reports zero pending "
                "upgrade operations: shared/models.py matches the schema produced "
                "by the migration chain (alembic upgrade head)."
            ),
            observed=(
                "Model/migration drift, three deltas:\n"
                "1. llm_models.provider_id FK: the migration chain created it "
                "WITHOUT ondelete=CASCADE; the model declares CASCADE (remove_fk "
                "llm_models_provider_id_fkey + add_fk).\n"
                "2. ix_mail_aliases_source index exists in the models but no "
                "migration creates it (remove_index).\n"
                "3. qos_policies.interface_id FK exists in the models but no "
                "migration creates it (add_fk).\n"
                "Known deferred item: the docstring of migration cd52fd4f0cd2 "
                "records this pre-existing drift as 'todo 21' — deliberate, but "
                "every future autogenerate sees it until a dedicated migration "
                "reconciles the three deltas."
            ),
            stack=STACK,
            test_node_id="test_bootstrap_migrations.py::test_model_migration_zero_diff",
            artifacts=("tests/e2e/runs/20261219013130-d7f4/artifacts/migrations_autogenerate_diff.txt",),
            suggestion=(
                "Add one reconciliation migration: recreate llm_models.provider_id "
                "with ondelete=CASCADE, create ix_mail_aliases_source, add "
                "qos_policies.interface_id — then todo 21 can be closed."
            ),
            status="known",
            evidence=(
                Evidence(
                    timestamp=T_DEPLOY,
                    excerpt=(
                        "FAILED: New upgrade operations detected: remove_fk "
                        "llm_models_provider_id_fkey (ondelete CASCADE), add_fk "
                        "llm_models.provider_id, remove_index ix_mail_aliases_source, "
                        "add_fk qos_policies.interface_id"
                    ),
                ),
            ),
        ),
        Defect(
            capability="deploy",
            layer="deployment",
            severity="major",
            repro="docker compose -f deployments/docker/docker-compose.yml config --services",
            expected=(
                "A plain `docker compose up -d` boots only the manager stack; "
                "privileged host-mutating agents start only when explicitly named "
                "or profile-gated."
            ),
            observed=(
                "firewall-service (:239), vpn-service (:276), node-agent (:304) and "
                "dns-service (:330) carry no `profiles:` key, so plain `up` starts "
                "all of them — each with privileged: true / network_mode: host "
                "(firewall, vpn, node-agent additionally pid: host per AGENTS.md: "
                "they mutate host netfilter, WireGuard config, systemd units and "
                "netplan). Only mail-service (profile 'mail', :195) and nginx "
                "(profile 'disabled', :90) are gated. The E2E runner works around "
                "this by booting an explicit service list and pinning 'no bare "
                "compose up' in lib/test_runner_contract.py — a fresh-host user "
                "following the README Quick Start gets host-mutating agents by "
                "default."
            ),
            stack=STACK,
            test_node_id="compose-up-starts-privileged-agents",
            suggestion=(
                "Gate the privileged agents behind compose profiles (like "
                "mail-service) so a plain `up` stays manager-only; document the "
                "profile names where the agents are described."
            ),
        ),
        Defect(
            capability="deploy",
            layer="deployment",
            severity="major",
            repro="grep -n GATEWAY_URL deployments/docker/docker-compose.yml",
            expected=(
                "Agent GATEWAY_URL is env-interpolated with a co-location default, "
                "so the documented distributed deployment (manager and agents on "
                "separate nodes) is configurable without editing the compose file."
            ),
            observed=(
                "firewall-service (:248) and vpn-service (:284) hardcode "
                "GATEWAY_URL: http://127.0.0.1:8010 — not interpolated from any "
                "env var; only node-agent interpolates "
                "(${NODE_GATEWAY_URL:-http://127.0.0.1:8010}, :319). The hardcoded "
                "loopback assumes manager and agent share one host network "
                "namespace, which breaks the README 'Manager and Agent Nodes' "
                "topology (agent calls home across the network) and silently "
                "differs from the node-agent's configurable default."
            ),
            stack=STACK,
            test_node_id="agent-gateway-url-hardcoded-localhost",
            suggestion=(
                "Interpolate all three as ${<SERVICE>_GATEWAY_URL:-http://127.0.0.1:8010} "
                "for a uniform single-host default."
            ),
        ),
        Defect(
            capability="dns",
            layer="deployment",
            severity="major",
            repro=(
                "grep -n DNS_PUBLISH_ADDR deployments/docker/docker-compose.yml "
                "deployments/docker/.env.example"
            ),
            expected=(
                "dns-service binds 53/udp+tcp on an address that works on any host "
                "by default; a production-specific IP must be opt-in."
            ),
            observed=(
                "Ports default to the production host's public IP: "
                "'${DNS_PUBLISH_ADDR:-46.4.63.216}:53:53/udp' and '.../tcp' "
                "(compose :347-348), and .env.example ships DNS_PUBLISH_ADDR=46.4.63.216 "
                "(:66). On any other host `docker compose up dns-service` fails: "
                "the address is not assigned to the host, so the bind is refused."
            ),
            stack=STACK,
            test_node_id="dns-publish-addr-defaults-to-production-ip",
            suggestion=(
                "Default DNS_PUBLISH_ADDR to 0.0.0.0 and keep the production IP in "
                ".env only."
            ),
        ),
        Defect(
            capability="mail",
            layer="deployment",
            severity="minor",
            repro="grep -n -A2 'mail_data:' deployments/docker/docker-compose.yml",
            expected=(
                "A fresh-host `docker compose up` (mail profile) provisions every "
                "volume it needs; external volumes are opt-in, not required."
            ),
            observed=(
                "mail_data is declared `external: true` with "
                "`name: ${MAIL_DATA_VOLUME:-viswall_mail_data}` (compose :403-405); "
                "mail-service bind-mounts it (:219). Compose refuses to start "
                "mail-service until the operator creates that named volume by hand "
                "(`docker volume create viswall_mail_data`). The E2E runner works "
                "around this by creating and tearing down a per-run external volume "
                "(tests/e2e/run_e2e.sh)."
            ),
            stack=STACK,
            test_node_id="external-mail-volume-must-pre-exist",
            suggestion=(
                "Ship a non-external default volume and document the external name "
                "as the production override (MAIL_DATA_VOLUME already exists)."
            ),
        ),
        Defect(
            capability="mail",
            layer="deployment",
            severity="major",
            repro="grep -n ollama deployments/docker/docker-compose.yml",
            expected=(
                "Heavyweight optional services (local LLM inference and its model "
                "download) are profile-gated so a plain `up` never starts them."
            ),
            observed=(
                "`ollama` (:164-180) and `ollama-pull` (:376-391) define no "
                "`profiles:` key, so plain `docker compose up` starts both: "
                "ollama-pull loops `curl -X POST /api/pull qwen3.5:9b` (:384) until "
                "the multi-GB model download succeeds — an unbounded pull loop "
                "triggered by any `up`, including manager-only intentions. By "
                "contrast api-gateway reaches Ollama via "
                "${OLLAMA_URL:-http://ollama:11434} (:44), so the pull side is the "
                "only uncontrolled part."
            ),
            stack=STACK,
            test_node_id="ollama-no-profile-unbounded-model-pull",
            suggestion=(
                "Profile-gate ollama + ollama-pull (e.g. profile 'llm'), matching "
                "the mail profile pattern."
            ),
        ),
        Defect(
            capability="web",
            layer="deployment",
            severity="minor",
            repro="grep -n profiles deployments/docker/docker-compose.yml",
            expected=(
                "The E2E web lane and production terminate TLS on the same nginx "
                "configuration, or the gap is recorded and owned."
            ),
            observed=(
                "Production (viswall.webmasters.co.at) terminates TLS on a HOST "
                "nginx; the compose nginx is profile 'disabled' (:90) and is what "
                "the E2E lane drives. Host nginx specifics — Let's Encrypt/certbot "
                "issuance and renewal, rate limits, security headers, the /sogo "
                "proxy, dual-stack listens — are untested by E2E (the lane parks "
                "the sogo upstream on loopback). Recorded deliberately in "
                "tests/e2e/docs/web-parity.md ('NOT covered — record, do not "
                "silently accept'); host-level checks belong in tests/post_deploy/."
            ),
            stack=STACK,
            test_node_id="compose-nginx-host-nginx-parity-gap",
        ),
        # ------------------------------------------------------------------
        # REFIXED on this branch (detected by the suite, fixed here)
        # ------------------------------------------------------------------
        Defect(
            capability="deploy",
            layer="deployment",
            severity="minor",
            repro=(
                "grep -n 'COMPOSE_PROJECT_NAME\\|IPV6_SUBNET' "
                "deployments/docker/docker-compose.yml deployments/docker/.env.example"
            ),
            expected=(
                "Compose project name and IPv6 subnet come from env with "
                "prod-identical defaults, so a second stack (e.g. the E2E run) can "
                "coexist with production without file edits."
            ),
            observed=(
                "Was: hardcoded top-level `name: viswall` and fixed "
                "`subnet: fd00:42::/64` — a second viswall compose stack collided "
                "with the project name and any existing docker network collided "
                "with the subnet. Fixed on this branch by commit aa594cd: "
                "`name: ${COMPOSE_PROJECT_NAME:-viswall}` (:1) and "
                "`subnet: ${IPV6_SUBNET:-fd00:42::/64}` (:415), both documented in "
                ".env.example (lines 29 and 77); the E2E runner generates a per-run "
                "project name and rotates overlapping subnets (lib/env_gen.py)."
            ),
            stack=STACK,
            test_node_id="compose-project-name-and-subnet-parameterized",
            status="refixed",
            evidence=(
                Evidence(
                    timestamp=T_DEPLOY,
                    excerpt=(
                        "commit aa594cd 'build(compose): parameterize compose base "
                        "and add E2E override' — name/subnet now env-driven with "
                        "prod-identical defaults"
                    ),
                ),
            ),
        ),
        Defect(
            capability="auth",
            layer="api",
            severity="major",
            repro=(
                "tests/e2e/.venv/bin/python -m pytest "
                "tests/e2e/test_auth_bootstrap.py::test_instance_1_exists_with_the_chosen_api_key -q"
            ),
            expected=(
                "POST /instances honors InstanceCreate.api_key: the instance is "
                "created with the key the caller requested, which the bootstrap "
                "handshake then verifies via GET /instances/1/api-key."
            ),
            observed=(
                "Was: routers/instances.py ignored the client-supplied api_key on "
                "create, so the bootstrap handshake's chosen key never landed on "
                "the instance and agent enrollment with that key broke. Detected "
                "by the E2E bootstrap lane; fixed in commit d5d0d37 "
                "('fix(instances): honor the documented api_key on instance "
                "creation', services/api-gateway/routers/instances.py)."
            ),
            stack=STACK,
            test_node_id="instances-create-ignored-requested-api-key",
            status="refixed",
            evidence=(
                Evidence(
                    timestamp=T_DEPLOY,
                    excerpt=(
                        "commit d5d0d37 'fix(instances): honor the documented "
                        "api_key on instance creation' — routers/instances.py, +5/-2"
                    ),
                ),
            ),
        ),
        Defect(
            capability="web",
            layer="deployment",
            severity="major",
            repro="tests/e2e/.venv/bin/python -m pytest tests/e2e/test_web_playwright.py -q",
            expected=(
                "The nginx entrypoint renders only the template placeholders; nginx "
                "runtime variables ($host, $http_upgrade, $uri, $args) pass through "
                "envsubst untouched."
            ),
            observed=(
                "Was: unfiltered `envsubst` rewrote ALL $vars in nginx.conf.template, "
                "blanking nginx runtime variables such as $host/$http_upgrade in "
                "proxy_set_header lines — wrong Host header on every proxied request "
                "and dead WebSocket upgrades. Detected by the real-stack web lane; "
                "fixed in commit 8c407d7 ('fix(nginx): restrict envsubst to template "
                "placeholders', deployments/docker/nginx/entrypoint.sh)."
            ),
            stack=STACK,
            test_node_id="nginx-entrypoint-envsubst-blanks-nginx-vars",
            status="refixed",
            evidence=(
                Evidence(
                    timestamp=T_DEPLOY,
                    excerpt=(
                        "commit 8c407d7 'fix(nginx): restrict envsubst to template "
                        "placeholders' — envsubst limited to the explicit "
                        "placeholder list"
                    ),
                ),
            ),
        ),
        Defect(
            capability="web",
            layer="deployment",
            severity="blocker",
            repro="tests/e2e/.venv/bin/python -m pytest tests/e2e/test_web_playwright.py -q",
            expected=(
                "The compose nginx proxies the SPA upstream to the port web-ui "
                "actually listens on, and keeps the /api prefix the SPA's requests "
                "carry."
            ),
            observed=(
                "Was (two defects, one file, found by the web lane — see "
                "tests/e2e/docs/web-parity.md 'Defects found by wiring this lane'):\n"
                "1. upstream web_ui pointed at web-ui:3000 while the web-ui "
                "container nginx listens on 80 (web-ui/nginx.conf, Dockerfile "
                "EXPOSE 80) — https:// 502'd on every page load.\n"
                "2. location /api/ used proxy_pass with a trailing slash, which "
                "strips the /api prefix the SPA expects — API calls 404'd.\n"
                "Fixed in commit 690ed08 ('fix(nginx): proxy web_ui to port 80 and "
                "keep the /api prefix', nginx.conf.template)."
            ),
            stack=STACK,
            test_node_id="nginx-upstream-port-and-api-prefix",
            status="refixed",
            evidence=(
                Evidence(
                    timestamp=T_DEPLOY,
                    excerpt=(
                        "commit 690ed08 'fix(nginx): proxy web_ui to port 80 and "
                        "keep the /api prefix' — upstream web-ui:80, proxy_pass "
                        "without prefix-stripping slash"
                    ),
                ),
            ),
        ),
        # ------------------------------------------------------------------
        # DOC defects (T13 docs oracle lane) — frozen copies of what
        # docs/defects.py emits; keys/IDs identical to the live lane
        # ------------------------------------------------------------------
        Defect(
            capability="docs",
            layer="documentation",
            severity="doc",
            repro=(
                "tests/e2e/.venv/bin/python -m pytest "
                "tests/e2e/docs/test_doc_oracles.py::test_env_documentation_matches_stack_truth -q"
            ),
            expected=(
                "Every environment variable documented in README.md, AGENTS.md and "
                "deployments/docker/.env.example matches the shipped stack: *_PORT "
                "sample values equal the code defaults, every documented variable "
                "is referenced by docker-compose.yml or service code, and every "
                "compose-required variable is documented in .env.example."
            ),
            observed=(
                "- deployments/docker/.env.example:54: documents VPN_AGENT_PORT=8082 "
                "but the service code default is VPN_AGENT_PORT=8083 (os.getenv) — "
                "the sample points at the wrong port\n"
                "- README.md:99: documents ACME_EMAIL but neither .env.example, "
                "docker-compose.yml nor service code references it"
            ),
            stack=STACK,
            test_node_id=(
                "tests/e2e/docs/test_doc_oracles.py::"
                "test_env_documentation_matches_stack_truth"
            ),
            artifacts=("tests/e2e/runs/docs/docs-findings/test_env_documentation_matches_stack_truth.json",),
            suggestion=(
                "Align .env.example port samples with the service code defaults "
                "and drop or fix documented variables the stack never reads."
            ),
            evidence=(
                Evidence(
                    timestamp=T_DOCS,
                    excerpt=(
                        "deployments/docker/.env.example:54: VPN_AGENT_PORT=8082 vs "
                        "code default 8083; README.md:99: ACME_EMAIL unreferenced"
                    ),
                ),
            ),
        ),
        Defect(
            capability="docs",
            layer="documentation",
            severity="doc",
            repro=(
                "tests/e2e/.venv/bin/python -m pytest "
                "tests/e2e/docs/test_doc_oracles.py::test_tested_flows_are_documented_with_valid_commands -q"
            ),
            expected=(
                "Every capability exercised by the E2E suite (manifest.yaml) is "
                "documented in the in-scope docs, and compose-editing instructions "
                "('uncomment the X block') match the actual "
                "deployments/docker/docker-compose.yml."
            ),
            observed=(
                "- README.md:200: instructs to uncomment 'mail-service' but the "
                "compose file already defines it (:194) — it is enabled "
                "(profile 'mail'), not commented out\n"
                "- README.md:224: instructs to uncomment 'dns-service' but the "
                "compose file already defines it (:330) — it is enabled, not "
                "commented out"
            ),
            stack=STACK,
            test_node_id=(
                "tests/e2e/docs/test_doc_oracles.py::"
                "test_tested_flows_are_documented_with_valid_commands"
            ),
            artifacts=(
                "tests/e2e/runs/docs/docs-findings/test_tested_flows_are_documented_with_valid_commands.json",
            ),
            suggestion=(
                "Replace the stale 'uncomment' instructions with the profile-based "
                "start commands the compose file actually uses."
            ),
            evidence=(
                Evidence(
                    timestamp=T_DOCS,
                    excerpt=(
                        "README.md:200 stale 'uncomment mail-service'; README.md:224 "
                        "stale 'uncomment dns-service' — both services are defined "
                        "in docker-compose.yml"
                    ),
                ),
            ),
        ),
        Defect(
            capability="docs",
            layer="documentation",
            severity="doc",
            repro=(
                "tests/e2e/.venv/bin/python -m pytest "
                "tests/e2e/docs/test_doc_oracles.py::test_doc_claims_match_source_of_truth -q"
            ),
            expected=(
                "Endpoints, CLI commands and API-server claims in the in-scope "
                "docs match the gateway/agent routes and the viswall CLI command "
                "tree."
            ),
            observed=(
                "- gap_analysis.md:15: claims mail-service has no API server, but "
                "services/mail-service/mail_agent.py defines a FastAPI app\n"
                "- gap_analysis.md:28: same stale claim\n"
                "- gap_analysis.md:35: same stale claim"
            ),
            stack=STACK,
            test_node_id=(
                "tests/e2e/docs/test_doc_oracles.py::"
                "test_doc_claims_match_source_of_truth"
            ),
            artifacts=("tests/e2e/runs/docs/docs-findings/test_doc_claims_match_source_of_truth.json",),
            suggestion=(
                "Update gap_analysis.md: the mail agent now serves a FastAPI app "
                "with GET /stats, /health, /logs and POST /reload, /classify, "
                "/dkim/install."
            ),
            evidence=(
                Evidence(
                    timestamp=T_DOCS,
                    excerpt=(
                        "gap_analysis.md:15/28/35: stale 'no API server' claim "
                        "about mail-service — mail_agent.py defines a FastAPI app"
                    ),
                ),
            ),
        ),
        Defect(
            capability="docs",
            layer="documentation",
            severity="doc",
            repro=(
                "tests/e2e/.venv/bin/python -m pytest "
                "tests/e2e/docs/test_doc_oracles.py::test_documented_destructive_ops_carry_warnings -q"
            ),
            expected=(
                "Every destructive command presented in the in-scope docs carries a "
                "disposable-environment warning (backup, snapshot, maintenance "
                "window, test/staging/VM) in its section."
            ),
            observed=(
                "- AGENTS.md:100: presents destructive command "
                "'python -m alembic downgrade -1' without a disposable-environment "
                "warning in its section"
            ),
            stack=STACK,
            test_node_id=(
                "tests/e2e/docs/test_doc_oracles.py::"
                "test_documented_destructive_ops_carry_warnings"
            ),
            artifacts=(
                "tests/e2e/runs/docs/docs-findings/test_documented_destructive_ops_carry_warnings.json",
            ),
            suggestion=(
                "Add a warning next to the bare `alembic downgrade -1` snippet "
                "naming the environments it is safe to run against."
            ),
            evidence=(
                Evidence(
                    timestamp=T_DOCS,
                    excerpt=(
                        "AGENTS.md:100: 'python -m alembic downgrade -1' presented "
                        "without a disposable-environment warning"
                    ),
                ),
            ),
        ),
    ]


def main() -> None:
    for defect in _defects():
        path = write(defect, SEED_DIR)
        print(f"{path.name}  <-  {defect.status:7s}  {defect.capability}|{defect.test_node_id}")


if __name__ == "__main__":
    main()
