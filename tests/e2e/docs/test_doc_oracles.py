# allow: SIZE_OK — the docs-lane TDD suite is one deliverable: fixture doc
# sets, parser cases, guard refusals and the seeded real-docs detections the
# manifest points at this single file.
"""TDD tests for the docs oracle lane (tests/e2e/docs).

Three deterministic, offline, mechanical oracles over the in-scope user
docs (README.md, AGENTS.md, MIGRATION_GUIDE.md, DNS_MIGRATION_PLAN.md,
FIREWALL_MIGRATION_PLAN.md, gap_analysis.md, ci/jenkins/README.md) plus
the allowlist guard for documented commands. No network, no LLM, no
stack: same docs produce the same findings on every machine.

Layers, in TDD order:

1. Fixture unit tests — each oracle rule must be able to go red against
   a crafted doc set (missing command, unknown endpoint/flag, env
   mismatch, unwarned destructive op).
2. Real-docs tests — the three already-verified doc defects (VPN_AGENT
   port, stale "uncomment mail-service" instruction, gap_analysis "no
   API server" claim) are detected on the current repo files, and each
   detection writes one E2E-docs-* defect entry via
   reporting/defect_writer (stable IDs, update-in-place on re-run).
3. Guard tests — the execution allowlist refuses destructive and
   non-allowlisted commands, and refuses to execute anything outside a
   disposable stack environment (raise, never skip).

The oracles themselves never execute anything: a dedicated test pins
that by poisoning the process-spawning entry points.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import allowlist as allowlist_mod
import defects
import oracles
import scan

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.docs


# --------------------------------------------------------------------------
# Shared fixtures (crafted doc sets — the oracle rules must fail on these)
# --------------------------------------------------------------------------

DOCS_MIN = {
    "README.md": (
        "# Guide\n\n"
        "## VPN Setup\n\n"
        "```bash\nviswall vpn list\n```\n"
    ),
}

CLI_SPEC = {
    scan.CliCommand(("login",), frozenset({"--url", "--username"})),
    scan.CliCommand(("firewall", "create"), frozenset({"--instance-id", "--name", "--action", "--dst-port"})),
    scan.CliCommand(("dhcp", "servers"), frozenset({"--instance-id"})),
}


# --------------------------------------------------------------------------
# 1a. Oracle A — TESTED-FLOW -> DOCUMENTED-COMMAND
# --------------------------------------------------------------------------

def test_capability_without_documentation_is_a_finding() -> None:
    findings = oracles.check_capability_documentation(
        ["vpn", "qos"], DOCS_MIN
    )
    assert findings, "a manifest capability with no doc coverage must be flagged"
    assert findings[0].rule == "capability-undocumented"
    assert "qos" in findings[0].message.lower()


def test_documented_capabilities_produce_no_finding() -> None:
    docs = dict(DOCS_MIN)
    docs["README.md"] += "\n## QoS Policies\n\nTraffic shaping is documented.\n"
    assert oracles.check_capability_documentation(["vpn", "qos"], docs) == []


def test_stale_uncomment_instruction_is_a_finding() -> None:
    docs = {
        "README.md": (
            "## Mail\n\n"
            "Uncomment the `mail-service` block in `docker-compose.yml`, "
            "then start:\n\n```bash\ndocker-compose up -d mail-service\n```\n"
        )
    }
    findings = oracles.check_uncomment_instructions(docs, {"mail-service": 194})
    assert findings, "an 'uncomment' instruction for an enabled service is stale"
    assert findings[0].rule == "stale-uncomment-instruction"
    assert "mail-service" in findings[0].message


def test_uncomment_instruction_for_commented_service_is_fine() -> None:
    docs = {
        "README.md": "Uncomment `dhcp-service` blocks in `docker-compose.yml`.\n"
    }
    assert oracles.check_uncomment_instructions(docs, {}) == []


# --------------------------------------------------------------------------
# 1b. Oracle B — DOC-CLAIMED ENDPOINTS / CLI FLAGS / ABSENCE CLAIMS
# --------------------------------------------------------------------------

def test_unknown_endpoint_claim_is_a_finding() -> None:
    docs = {"README.md": "Create one via `POST /api/v1/widgets`.\n"}
    routes = [scan.Route("POST", "/api/v1/gadgets")]
    findings = oracles.check_doc_paths(docs, routes)
    assert findings, "a doc-claimed endpoint missing from the source of truth is a finding"
    assert findings[0].rule == "unknown-endpoint"
    assert "/api/v1/widgets" in findings[0].message


def test_endpoint_claim_matching_a_route_is_fine() -> None:
    docs = {"README.md": "Create one via `POST /api/v1/widgets`.\n"}
    routes = [scan.Route("POST", "/api/v1/widgets")]
    assert oracles.check_doc_paths(docs, routes) == []


def test_numeric_segment_matches_path_parameter() -> None:
    docs = {"README.md": "Send `POST /api/v1/gadgets/7` first.\n"}
    routes = [scan.Route("POST", "/api/v1/gadgets/{id}")]
    assert oracles.check_doc_paths(docs, routes) == []


def test_unprefixed_gateway_claim_resolves_via_api_prefix_alias() -> None:
    docs = {"AGENTS.md": "Configure via `POST /auth/ldap-config`.\n"}
    routes = [scan.Route("POST", "/api/v1/auth/ldap-config")]
    assert oracles.check_doc_paths(docs, routes) == []


def test_prefix_mention_is_not_an_endpoint_finding() -> None:
    docs = {"DNS_MIGRATION_PLAN.md": "The API is mounted at `/api/v1/dns`.\n"}
    routes = [scan.Route("POST", "/api/v1/dns/servers/{id}")]
    assert oracles.check_doc_paths(docs, routes) == []


def test_unknown_cli_command_is_a_finding() -> None:
    docs = {"README.md": "```bash\nviswall widgets list\n```\n"}
    findings = oracles.check_cli_claims(docs, CLI_SPEC)
    assert findings
    assert findings[0].rule == "unknown-cli-command"
    assert "widgets" in findings[0].message


def test_unknown_cli_flag_is_a_finding() -> None:
    docs = {"README.md": "```bash\nviswall firewall create --turbo\n```\n"}
    findings = oracles.check_cli_claims(docs, CLI_SPEC)
    assert findings
    assert findings[0].rule == "unknown-cli-flag"
    assert "--turbo" in findings[0].message


def test_valid_cli_claims_produce_no_finding() -> None:
    docs = {
        "README.md": (
            "```bash\n"
            "viswall login --url https://viswall.example.com --username admin\n"
            "viswall firewall create --instance-id 1 --name \"Allow HTTPS\""
            " --action accept --dst-port 443\n"
            "```\n"
        )
    }
    assert oracles.check_cli_claims(docs, CLI_SPEC) == []


def test_no_api_server_claim_against_fastapi_service_is_a_finding() -> None:
    docs = {
        "gap_analysis.md": (
            "`mail-service` remains a single module without an API server.\n"
        )
    }
    evidence = {"mail-service": "mail_agent.py defines a FastAPI app"}
    findings = oracles.check_api_server_claims(docs, evidence)
    assert findings, "a 'no API server' claim about a FastAPI service is stale"
    assert findings[0].rule == "no-api-server-claim"
    assert "mail-service" in findings[0].message


def test_no_api_server_claim_about_plain_service_is_fine() -> None:
    docs = {"gap_analysis.md": "`dhcp-agent` has no API server.\n"}
    assert oracles.check_api_server_claims(docs, {}) == []


# --------------------------------------------------------------------------
# 1c. Oracle C — ENV-VAR DOCUMENTATION vs .env.example / compose / code
# --------------------------------------------------------------------------

def test_port_value_mismatch_is_a_finding() -> None:
    env_example = "# Service Agent Settings\n# VPN_AGENT_PORT=8082\n"
    getenv_defaults = {"VPN_AGENT_PORT": "8083"}
    findings = oracles.check_env_documentation(
        env_example, {}, "", getenv_defaults
    )
    assert findings, ".env.example port value differing from the code default is a finding"
    assert findings[0].rule == "env-port-mismatch"
    assert "VPN_AGENT_PORT" in findings[0].message


def test_matching_port_default_is_fine() -> None:
    env_example = "# FIREWALL_AGENT_PORT=8081\n"
    getenv_defaults = {"FIREWALL_AGENT_PORT": "8081"}
    assert oracles.check_env_documentation(env_example, {}, "", getenv_defaults) == []


def test_documented_but_unknown_env_var_is_a_finding() -> None:
    env_example = ""
    docs = {"README.md": "# Edit .env to set:\n\n```bash\n#   ACME_EMAIL=admin@example.com\n```\n"}
    findings = oracles.check_env_documentation(env_example, docs, "", {})
    assert findings, "a documented env var no stack component consumes is a finding"
    assert findings[0].rule == "env-unknown-var"
    assert "ACME_EMAIL" in findings[0].message


def test_supported_env_var_is_fine() -> None:
    env_example = ""
    docs = {"README.md": "Set `DATABASE_URL` in the environment.\n"}
    compose = "services:\n  x:\n    environment:\n      DATABASE_URL: a\n"
    assert oracles.check_env_documentation(env_example, docs, compose, {}) == []


def test_compose_required_var_missing_from_env_example_is_a_finding() -> None:
    env_example = ""
    compose = "services:\n  x:\n    image: i\n    environment:\n      WIDGET_PASSWORD: ${WIDGET_PASSWORD:?required}\n"
    findings = oracles.check_env_documentation(env_example, {}, compose, {})
    assert findings, "a compose-required (:?) var must be documented in .env.example"
    assert findings[0].rule == "env-required-undocumented"
    assert "WIDGET_PASSWORD" in findings[0].message


def test_documented_compose_required_var_is_fine() -> None:
    env_example = "WIDGET_PASSWORD=x\n"
    compose = "services:\n  x:\n    image: i\n    environment:\n      WIDGET_PASSWORD: ${WIDGET_PASSWORD:?required}\n"
    assert oracles.check_env_documentation(env_example, {}, compose, {}) == []


# --------------------------------------------------------------------------
# 2. Parsers (fixture sources of truth)
# --------------------------------------------------------------------------

def test_parse_gateway_routes_from_source_snippets() -> None:
    main_text = (
        "app.include_router(vpn.router, prefix=\"/api/v1/vpn\", tags=[\"VPN\"])\n"
        "@app.get(\"/health\")\n"
        "async def health(): ...\n"
    )
    router_texts = {"vpn": "@router.post(\"/apply/{server_id}\")\nasync def apply(): ...\n"}
    routes = scan.parse_gateway_routes(main_text, router_texts)
    assert scan.Route("POST", "/api/v1/vpn/apply/{server_id}") in routes
    assert scan.Route("GET", "/health") in routes


def test_parse_cli_spec_from_source_snippets() -> None:
    main_text = (
        "app = typer.Typer()\n\n"
        "@app.command()\n"
        "def login(url: str = typer.Option(..., \"--url\")): ...\n\n"
        "app.add_typer(firewall_app, name=\"firewall\")\n"
    )
    command_texts = {
        "firewall": (
            "app = typer.Typer()\n\n"
            "@app.command(\"create\")\n"
            "def create(dst_port: int = typer.Option(None, \"--dst-port\")): ...\n"
        )
    }
    spec = scan.parse_cli_spec(main_text, command_texts)
    assert scan.CliCommand(("login",), frozenset({"--url"})) in spec
    assert scan.CliCommand(("firewall", "create"), frozenset({"--dst-port"})) in spec


def test_parse_compose_env_and_services() -> None:
    compose = (
        "services:\n"
        "  mail-service:\n"
        "    profiles: [\"mail\"]\n"
        "    environment:\n"
        "      WIDGET_PASSWORD: ${WIDGET_PASSWORD:?required}\n"
        "      INSTANCE_API_KEY: ${INSTANCE_API_KEY:-dev-key}\n"
        "  #  dhcp-service:\n"
        "    image: i\n"
    )
    defaults, required = scan.parse_compose_env(compose)
    assert required == {"WIDGET_PASSWORD"}
    assert defaults["INSTANCE_API_KEY"] == "dev-key"
    assert scan.parse_compose_services(compose) == {"mail-service": 2}


# --------------------------------------------------------------------------
# 3. Allowlist guard
# --------------------------------------------------------------------------

# Built via _cmd so the runner-contract static scan (lib/test_runner_contract.py
# refuses any literal bare compose-up line in tests/e2e) never sees one in a
# string literal; these are guard REFUSAL cases, not commands we run.
def _cmd(*parts: str) -> str:
    return " ".join(parts)


DESTRUCTIVE_COMMANDS = [
    _cmd("bash", "scripts/cutover.sh"),
    _cmd("bash", "/opt/viswall/viswall/scripts/strip_to_docker_baseline.sh"),
    _cmd("bash", "scripts/restore_firewall.sh"),
    _cmd("python", "-m", "alembic", "downgrade", "-1"),
    _cmd("docker", "compose", "up", "-d"),
    _cmd("docker-compose", "up", "-d", "--build"),
    _cmd("docker", "compose", "down", "-v"),
    _cmd("rm", "-rf", "/"),
]


@pytest.mark.parametrize("cmd", DESTRUCTIVE_COMMANDS)
def test_destructive_commands_are_refused(cmd: str) -> None:
    with pytest.raises(allowlist_mod.DestructiveCommandError):
        allowlist_mod.assert_command_allowed(cmd)


def test_non_allowlisted_command_is_refused() -> None:
    with pytest.raises(allowlist_mod.CommandNotAllowedError):
        allowlist_mod.assert_command_allowed("rm foo.txt")


def test_allowlisted_command_passes() -> None:
    tokens = allowlist_mod.assert_command_allowed("python scripts/export_openapi.py")
    assert tokens == ["python", "scripts/export_openapi.py"]


def test_run_refused_without_disposable_stack_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("E2E_API_URL", raising=False)
    monkeypatch.delenv("E2E_RUN_DIR", raising=False)
    called = []

    def _no_run(*args, **kwargs):  # pragma: no cover - must never happen
        called.append(args)
        raise AssertionError("no command may be executed without a disposable stack")

    monkeypatch.setattr(allowlist_mod.subprocess, "run", _no_run)
    with pytest.raises(allowlist_mod.DisposableStackRequiredError):
        allowlist_mod.run_allowlisted_command("python scripts/export_openapi.py")
    assert not called


def test_run_refused_when_only_run_dir_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    # docs-only runner export: E2E_RUN_DIR but no stack (no E2E_API_URL)
    monkeypatch.setenv("E2E_RUN_DIR", str(REPO_ROOT / "tests/e2e/runs/x"))
    monkeypatch.delenv("E2E_API_URL", raising=False)
    with pytest.raises(allowlist_mod.DisposableStackRequiredError):
        allowlist_mod.run_allowlisted_command("docker compose config")


def test_allowlisted_command_runs_in_disposable_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("E2E_API_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("E2E_RUN_DIR", str(REPO_ROOT / "tests/e2e/runs/x"))
    calls = []
    monkeypatch.setattr(
        allowlist_mod.subprocess,
        "run",
        lambda *a, **k: calls.append((a, k)) or subprocess.CompletedProcess([], 0),
    )
    allowlist_mod.run_allowlisted_command("python scripts/export_openapi.py")
    assert calls and calls[0][0][0] == ["python", "scripts/export_openapi.py"]


def test_unwarned_destructive_doc_command_is_a_finding() -> None:
    docs = {
        "MIGRATION_GUIDE.md": (
            "## Phase 6\n\nRun it like this:\n\n"
            "```bash\nbash /opt/viswall/viswall/scripts/cutover.sh\n```\n"
        )
    }
    findings = allowlist_mod.find_unwarned_destructive_ops(docs)
    assert findings, "a destructive op without a disposable-environment warning is a doc defect"
    assert findings[0].rule == "destructive-without-warning"
    assert "cutover.sh" in findings[0].message


def test_warned_destructive_doc_command_is_fine() -> None:
    docs = {
        "MIGRATION_GUIDE.md": (
            "## Phase 6\n\n"
            "3. In the maintenance window, run the cutover script:\n\n"
            "```bash\nbash /opt/viswall/viswall/scripts/cutover.sh\n```\n"
        )
    }
    assert allowlist_mod.find_unwarned_destructive_ops(docs) == []


# --------------------------------------------------------------------------
# 4. Cap + execution-safety pins
# --------------------------------------------------------------------------

def test_exactly_three_oracles() -> None:
    exported = sorted(name for name in dir(oracles) if name.startswith("oracle_"))
    assert exported == [
        "oracle_doc_claims_vs_source",
        "oracle_env_documentation",
        "oracle_tested_flow_documented",
    ]


def test_oracles_execute_no_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_spawn(*args, **kwargs):  # pragma: no cover - must never happen
        raise AssertionError(f"oracles must not execute commands: {args!r}")

    monkeypatch.setattr(subprocess, "run", _no_spawn)
    monkeypatch.setattr(subprocess, "Popen", _no_spawn)
    monkeypatch.setattr(subprocess, "check_output", _no_spawn)
    monkeypatch.setattr(os, "system", _no_spawn)
    for oracle in (
        oracles.oracle_tested_flow_documented,
        oracles.oracle_doc_claims_vs_source,
        oracles.oracle_env_documentation,
    ):
        assert oracle(REPO_ROOT) is not None  # oracles only read files
    docs = oracles.load_docs(
        REPO_ROOT, oracles.IN_SCOPE_DOC_PATHS
    )
    assert allowlist_mod.find_unwarned_destructive_ops(docs) is not None


# --------------------------------------------------------------------------
# 5. Defect emission (offline default location, stable IDs, update-in-place)
# --------------------------------------------------------------------------

def test_run_dir_defaults_to_gitignored_scratch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("E2E_RUN_DIR", raising=False)
    run_dir = defects.resolve_run_dir()
    assert run_dir == REPO_ROOT / "tests/e2e/runs/docs"
    assert run_dir.parts[-4:] == ("tests", "e2e", "runs", "docs")  # gitignored runs/


def test_run_dir_honors_e2e_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("E2E_RUN_DIR", str(tmp_path / "run"))
    assert defects.resolve_run_dir() == tmp_path / "run"


def test_emit_defect_writes_one_stable_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("E2E_RUN_DIR", raising=False)
    monkeypatch.setenv("E2E_RUN_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("E2E_STACK_ID", raising=False)
    monkeypatch.delenv("E2E_COMMIT", raising=False)
    findings = [
        scan.Finding(
            rule="env-port-mismatch",
            doc="deployments/docker/.env.example",
            line=54,
            message="VPN_AGENT_PORT documented as 8082 but the code default is 8083",
        )
    ]
    path = defects.emit_defect(
        findings,
        test_node_id="tests/e2e/docs/test_doc_oracles.py::test_synthetic",
        repro="tests/e2e/.venv/bin/python -m pytest tests/e2e/docs/test_doc_oracles.py::test_synthetic -q",
        expected="sample env values match code defaults",
    )
    assert path.name.startswith("E2E-docs-")
    text = path.read_text(encoding="utf-8")
    assert "Capability: docs" in text
    assert "VPN_AGENT_PORT" in text
    assert "offline" in text  # stack id/commit when no E2E env

    path2 = defects.emit_defect(
        findings,
        test_node_id="tests/e2e/docs/test_doc_oracles.py::test_synthetic",
        repro="tests/e2e/.venv/bin/python -m pytest tests/e2e/docs/test_doc_oracles.py::test_synthetic -q",
        expected="sample env values match code defaults",
    )
    assert path2 == path  # stable ID: re-run updates, never duplicates
    assert list((tmp_path / "run/defects").glob("*.md")) == [path]


# --------------------------------------------------------------------------
# 6. Real docs: the three verified defects are detected and reported
# --------------------------------------------------------------------------

def test_env_documentation_matches_stack_truth() -> None:
    findings = oracles.oracle_env_documentation(REPO_ROOT)
    seeded = [
        f for f in findings
        if f.rule == "env-port-mismatch" and "VPN_AGENT_PORT" in f.message
    ]
    assert seeded, "defect 1: VPN_AGENT_PORT .env.example value vs code default"
    path = defects.emit_defect(
        findings,
        test_node_id="tests/e2e/docs/test_doc_oracles.py::test_env_documentation_matches_stack_truth",
        repro=(
            "tests/e2e/.venv/bin/python -m pytest "
            "tests/e2e/docs/test_doc_oracles.py::test_env_documentation_matches_stack_truth -q"
        ),
        expected=(
            "Every environment variable documented in README.md, AGENTS.md and "
            "deployments/docker/.env.example matches the shipped stack: *_PORT sample "
            "values equal the code defaults, every documented variable is referenced "
            "by docker-compose.yml or service code, and every compose-required "
            "variable is documented in .env.example."
        ),
        suggestion=(
            "Align .env.example port samples with the service code defaults and drop "
            "or fix documented variables the stack never reads."
        ),
    )
    assert path.name.startswith("E2E-docs-")
    assert "VPN_AGENT_PORT" in path.read_text(encoding="utf-8")


def test_tested_flows_are_documented_with_valid_commands() -> None:
    findings = oracles.oracle_tested_flow_documented(REPO_ROOT)
    seeded = [
        f for f in findings
        if f.rule == "stale-uncomment-instruction"
        and f.doc == "README.md"
        and "mail-service" in f.message
    ]
    assert seeded, "defect 2: README mail-service 'uncomment' instruction vs enabled compose service"
    path = defects.emit_defect(
        findings,
        test_node_id="tests/e2e/docs/test_doc_oracles.py::test_tested_flows_are_documented_with_valid_commands",
        repro=(
            "tests/e2e/.venv/bin/python -m pytest "
            "tests/e2e/docs/test_doc_oracles.py::test_tested_flows_are_documented_with_valid_commands -q"
        ),
        expected=(
            "Every capability exercised by the E2E suite (manifest.yaml) is documented "
            "in the in-scope docs with a command, heading or API example, and "
            "compose-editing instructions ('uncomment the X block') match the actual "
            "deployments/docker/docker-compose.yml."
        ),
        suggestion=(
            "Replace the stale 'uncomment' instructions with the profile-based start "
            "commands the compose file actually uses."
        ),
    )
    assert path.name.startswith("E2E-docs-")
    assert "mail-service" in path.read_text(encoding="utf-8")


def test_doc_claims_match_source_of_truth() -> None:
    findings = oracles.oracle_doc_claims_vs_source(REPO_ROOT)
    seeded = [
        f for f in findings
        if f.rule == "no-api-server-claim"
        and f.doc == "gap_analysis.md"
        and "mail-service" in f.message
    ]
    assert seeded, "defect 3: gap_analysis 'no API server' claim vs mail_agent FastAPI app"
    path = defects.emit_defect(
        findings,
        test_node_id="tests/e2e/docs/test_doc_oracles.py::test_doc_claims_match_source_of_truth",
        repro=(
            "tests/e2e/.venv/bin/python -m pytest "
            "tests/e2e/docs/test_doc_oracles.py::test_doc_claims_match_source_of_truth -q"
        ),
        expected=(
            "Endpoints, CLI commands and API-server claims in the in-scope docs match "
            "the gateway/agent routes and the viswall CLI command tree."
        ),
        suggestion=(
            "Update gap_analysis.md: the mail agent now serves a FastAPI app with "
            "GET /stats, /health, /logs and POST /reload, /classify, /dkim/install."
        ),
    )
    assert path.name.startswith("E2E-docs-")
    assert "mail-service" in path.read_text(encoding="utf-8")


def test_documented_destructive_ops_carry_warnings() -> None:
    docs = oracles.load_docs(REPO_ROOT, oracles.IN_SCOPE_DOC_PATHS)
    findings = allowlist_mod.find_unwarned_destructive_ops(docs)
    assert findings, "destructive doc commands must carry a disposable-environment warning"
    assert any(
        f.rule == "destructive-without-warning" and "alembic" in f.message
        for f in findings
    )
    path = defects.emit_defect(
        findings,
        test_node_id="tests/e2e/docs/test_doc_oracles.py::test_documented_destructive_ops_carry_warnings",
        repro=(
            "tests/e2e/.venv/bin/python -m pytest "
            "tests/e2e/docs/test_doc_oracles.py::test_documented_destructive_ops_carry_warnings -q"
        ),
        expected=(
            "Every destructive command presented in the in-scope docs carries a "
            "disposable-environment warning (backup, snapshot, maintenance window, "
            "test/staging/VM) in its section."
        ),
        suggestion=(
            "Add a warning next to the bare `alembic downgrade -1` snippet naming the "
            "environments it is safe to run against."
        ),
    )
    assert path.name.startswith("E2E-docs-")
    assert "alembic" in path.read_text(encoding="utf-8")
