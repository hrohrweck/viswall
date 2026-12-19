# allow: SIZE_OK — the three doc oracles are one capped deliverable pinned to
# this filename by the lane contract (exactly three oracles, no more); the
# check functions ARE the oracle rules and the repo wrappers, so splitting
# them out would scatter the contract other agents and the manifest rely on.
"""The three deterministic doc-weakness oracles (exactly three, capped).

Same docs -> same findings, on every machine: pure text/AST analysis,
no network, no LLM, no command execution.

Oracle A — TESTED-FLOW -> DOCUMENTED-COMMAND
    Every capability the E2E suite exercises (manifest.yaml) must be
    mentioned (word-bounded, case-insensitive, via its alias set) in at
    least one in-scope doc, and compose-editing instructions ("uncomment
    the X block") must match the actual docker-compose.yml: an
    instruction to uncomment a service the compose file already defines
    is stale (it is enabled/profile-gated, not commented out).

Oracle B — DOC-CLAIMED ENDPOINTS / CLI FLAGS / ABSENCE CLAIMS vs SOURCE
    Source of truth choice (documented): scripts/export_openapi.py needs
    the api-gateway's full dependency tree and no openapi.json is
    checked in (it is gitignored), so the deterministic offline source
    is a parse of services/api-gateway/main.py (include_router prefixes)
    + routers/*.py (@router decorators) for gateway routes, @app/@router
    decorators in services/*/ for agent routes, and an AST parse of
    sdk/cli/viswall_cli for the typer command tree. Rules: a path claimed
    in a doc (backtick span, fenced line, or "METHOD /path" mention)
    must match a route — digit segments match {param} segments, gateway
    routes also match without their /api/v1 prefix, and a standalone
    path that is a prefix of some route is fine; a fenced `viswall ...`
    command line must resolve to a known command with known flags; and
    a "no API server" claim about a service whose sources define a
    FastAPI app is stale.

Oracle C — ENV-VAR DOCUMENTATION vs .env.example / compose / code
    Doc scope is README.md + AGENTS.md + deployments/docker/.env.example
    (the files users read for environment setup; the migration plans
    document one-off migration variables, out of scope). Rules: for
    *_PORT variables, the .env.example sample value must equal the
    service code default (os.getenv); a variable documented in README/
    AGENTS (backticked uppercase identifier, table cell or fenced
    VAR=/export VAR= assignment) must be referenced by docker-compose.yml
    or service code; and every compose-required (`:?`) variable must be
    documented in .env.example.

Each oracle has a repo-root wrapper plus pure check functions; the pure
functions are what the fixture unit tests drive.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

import scan
from scan import CliCommand, Finding, Route

REPO_ROOT = Path(__file__).resolve().parents[3]

IN_SCOPE_DOC_PATHS: tuple[str, ...] = (
    "README.md",
    "AGENTS.md",
    "MIGRATION_GUIDE.md",
    "DNS_MIGRATION_PLAN.md",
    "FIREWALL_MIGRATION_PLAN.md",
    "gap_analysis.md",
    "ci/jenkins/README.md",
)
# Env-var documentation scope (README + AGENTS + .env.example).
ENV_DOC_PATHS: tuple[str, ...] = ("README.md", "AGENTS.md")
ENV_EXAMPLE_PATH = "deployments/docker/.env.example"
COMPOSE_PATH = "deployments/docker/docker-compose.yml"
MANIFEST_PATH = "tests/e2e/manifest.yaml"
GATEWAY_MAIN_PATH = "services/api-gateway/main.py"
CLI_MAIN_PATH = "sdk/cli/viswall_cli/main.py"
CLI_COMMANDS_DIR = "sdk/cli/viswall_cli/commands"

# Manifest capability -> documented surface aliases (word-bounded,
# case-insensitive). A capability with none of its aliases in any
# in-scope doc is undocumented.
CAPABILITY_ALIASES: dict[str, tuple[str, ...]] = {
    "auth": ("authentication", "login"),
    "firewall": ("firewall",),
    "nat": (r"\bnat\b",),
    "dns": (r"\bdns\b", r"\bbind\b"),
    "dhcp": (r"\bdhcp\b", r"\bkea\b"),
    "mail": (r"\bmail\b", r"\bexim\b", r"\bsogo\b"),
    "vpn": (r"\bvpn\b", r"\bwireguard\b", r"\bipsec\b", r"\bopenvpn\b"),
    "qos": (r"\bqos\b", r"traffic[- ]shaping"),
    "metrics": (r"\bmetrics\b", r"\bprometheus\b", r"\bgrafana\b"),
    "web": (r"\bweb[- ]ui\b", r"\breact\b", r"\bspa\b"),
    "cli": (r"\bcli\b", r"viswall-cli"),
    "docs": (r"\bdocs?\b", r"\bdocumentation\b"),
}

_UNCOMMENT_RE = re.compile(r"[Uu]ncomment[^\n]{0,200}")
_METHOD_PATH_RE = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[A-Za-z0-9_{}-]+(?:/[A-Za-z0-9_{}-]+)*)"
)
_NO_API_SERVER_RE = re.compile(
    r"\b(?:no|without an?|without)\s+API\s+server\b"
)
_SERVICE_TOKEN_RE = re.compile(r"\b([a-z][a-z0-9]*(?:-service|-agent))\b")
_BACKTICK_PATH_RE = re.compile(r"^(?:[A-Z]+\s+)?(/[A-Za-z0-9_{}-]+)$")
_VALID_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$|^\{[^}]+\}$")
_ENV_NAME_SHAPE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_ENV_VALUE_RE = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]*)\s*=\s*(.*?)\s*$")


# --------------------------------------------------------------------------
# Loading helpers (repo-root side; pure checks take plain strings)
# --------------------------------------------------------------------------

def load_docs(repo_root: Path, paths: tuple[str, ...] | list[str]) -> dict[str, str]:
    """In-scope docs as {relative path: text}; missing docs fail loud."""
    docs: dict[str, str] = {}
    for rel in paths:
        path = repo_root / rel
        if not path.is_file():
            raise FileNotFoundError(f"in-scope doc missing: {rel}")
        docs[rel] = path.read_text(encoding="utf-8")
    return docs


def manifest_capabilities(repo_root: Path) -> list[str]:
    """Capability names from tests/e2e/manifest.yaml (via lib.manifest)."""
    from lib.manifest import load_manifest  # tests/e2e owns the manifest

    return sorted(load_manifest(repo_root / MANIFEST_PATH).keys())


def _service_texts(repo_root: Path) -> list[tuple[str, str]]:
    files = scan.service_python_files(repo_root / "services")
    return [(str(p.relative_to(repo_root)), p.read_text(encoding="utf-8")) for p in files]


# --------------------------------------------------------------------------
# Oracle A — TESTED-FLOW -> DOCUMENTED-COMMAND
# --------------------------------------------------------------------------

def check_capability_documentation(
    capabilities: list[str], docs: dict[str, str]
) -> list[Finding]:
    findings: list[Finding] = []
    for capability in capabilities:
        aliases = CAPABILITY_ALIASES.get(capability, (re.escape(capability),))
        documented = any(
            re.search(alias, text, re.IGNORECASE)
            for text in docs.values()
            for alias in aliases
        )
        if not documented:
            findings.append(
                Finding(
                    rule="capability-undocumented",
                    doc=MANIFEST_PATH,
                    line=0,
                    message=(
                        f"capability '{capability}' is exercised by the E2E suite "
                        f"but no in-scope doc mentions it (aliases: "
                        f"{', '.join(a.replace(chr(92) + 'b', '') for a in aliases)})"
                    ),
                )
            )
    return findings


def check_uncomment_instructions(
    docs: dict[str, str], compose_services: dict[str, int]
) -> list[Finding]:
    findings: list[Finding] = []
    for doc, text in sorted(docs.items()):
        for lineno, line in enumerate(text.splitlines(), 1):
            m = _UNCOMMENT_RE.search(line)
            if not m:
                continue
            sentence = m.group(0)
            for service, compose_line in sorted(compose_services.items()):
                if re.search(rf"\b{re.escape(service)}\b", sentence):
                    findings.append(
                        Finding(
                            rule="stale-uncomment-instruction",
                            doc=doc,
                            line=lineno,
                            message=(
                                f"doc instructs to uncomment '{service}' but "
                                f"{COMPOSE_PATH} already defines it (line "
                                f"{compose_line}) — it is enabled, not commented "
                                f"out (start it explicitly / via its profile)"
                            ),
                        )
                    )
    return findings


def oracle_tested_flow_documented(repo_root: Path) -> list[Finding]:
    docs = load_docs(repo_root, IN_SCOPE_DOC_PATHS)
    compose = (repo_root / COMPOSE_PATH).read_text(encoding="utf-8")
    return check_capability_documentation(
        manifest_capabilities(repo_root), docs
    ) + check_uncomment_instructions(docs, scan.parse_compose_services(compose))


# --------------------------------------------------------------------------
# Oracle B — DOC-CLAIMED ENDPOINTS / CLI FLAGS / ABSENCE CLAIMS
# --------------------------------------------------------------------------

def _segments(path: str) -> list[str]:
    return [seg for seg in path.split("/") if seg]


def _shape_equal(claim: list[str], route: list[str]) -> bool:
    if len(claim) != len(route):
        return False
    for a, b in zip(claim, route):
        if a == b:
            continue
        a_param, b_param = a.startswith("{"), b.startswith("{")
        if a_param and b_param:
            continue
        if a.isdigit() and b_param:
            continue
        if b.isdigit() and a_param:
            continue
        return False
    return True


def _claim_matches(claim: list[str], method: str | None, routes: list[Route]) -> bool:
    for route in routes:
        route_segs = _segments(route.path)
        if method is not None and route.method != method:
            continue
        if _shape_equal(claim, route_segs):
            return True
        # gateway routes also answer under their /api/v1-stripped form
        if route_segs[:2] == ["api", "v1"] and _shape_equal(claim, route_segs[2:]):
            return True
        if method is None:
            # a standalone path that is a prefix of a real route (e.g.
            # "the API is mounted at /api/v1/dns") is a mention, not a claim
            if route_segs[: len(claim)] == claim:
                return True
            if route_segs[:2] == ["api", "v1"] and route_segs[2 : 2 + len(claim)] == claim:
                return True
    return False


def _endpoint_claims(docs: dict[str, str]) -> list[tuple[str, int, str | None, str]]:
    """(doc, line, method-or-None, path) claimed in backticks/fences/prose."""
    claims: set[tuple[str, int, str | None, str]] = set()

    def candidate(path: str) -> list[str] | None:
        segs = _segments(path)
        if not segs or segs[0] in scan.FS_ROOT_SEGMENTS:
            return None  # filesystem path, not an endpoint
        if not all(_VALID_SEGMENT_RE.match(seg) for seg in segs):
            return None  # wildcard/variable/dotted token, not a route path
        return segs

    for doc, text in sorted(docs.items()):
        for lineno, span in scan.backtick_spans(text):
            span = span.strip().rstrip("/")
            m = _BACKTICK_PATH_RE.match(span)
            if m:
                segs = candidate(m.group(1))
                if segs and len(segs) >= 2:
                    claims.add((doc, lineno, None, m.group(1)))
        for lineno, content in scan.fenced_lines(text):
            for token in content.split():
                if token.startswith("/"):
                    segs = candidate(token)
                    if segs and len(segs) >= 2:
                        claims.add((doc, lineno, None, token))
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in _METHOD_PATH_RE.finditer(line):
                segs = candidate(m.group(2))
                if segs:
                    claims.add((doc, lineno, m.group(1), m.group(2)))
    # a bare backtick/fence claim on the same line as a "METHOD /path"
    # claim is the same claim; keep the method'd (stricter) one only
    methoded = {(doc, line, path) for doc, line, method, path in claims if method}
    return sorted(
        claim
        for claim in claims
        if claim[2] is not None or (claim[0], claim[1], claim[3]) not in methoded
    )


def check_doc_paths(
    docs: dict[str, str], routes: list[Route]
) -> list[Finding]:
    findings: list[Finding] = []
    for doc, line, method, path in _endpoint_claims(docs):
        if not _claim_matches(_segments(path), method, routes):
            method_txt = f"{method} " if method else ""
            findings.append(
                Finding(
                    rule="unknown-endpoint",
                    doc=doc,
                    line=line,
                    message=(
                        f"doc claims endpoint '{method_txt}{path}' but no gateway "
                        f"or agent route matches it"
                    ),
                )
            )
    return findings


def check_cli_claims(
    docs: dict[str, str], commands: set[CliCommand]
) -> list[Finding]:
    findings: list[Finding] = []
    known_paths = {cmd.path for cmd in commands}
    flags_by_path = {cmd.path: cmd.flags for cmd in commands}
    for doc, text in sorted(docs.items()):
        for lineno, content in scan.fenced_lines(text):
            for line in content.split("\n"):
                line = line.strip()
                if not line.startswith("viswall "):
                    continue
                try:
                    tokens = shlex.split(line)
                except ValueError:
                    continue
                words: list[str] = []
                for token in tokens[1:]:
                    if token.startswith("-"):
                        break
                    words.append(token)
                claimed_flags = {t for t in tokens[1:] if t.startswith("--")}
                command: tuple[str, ...] | None = None
                for depth in range(min(len(words), 3), 0, -1):
                    if tuple(words[:depth]) in known_paths:
                        command = tuple(words[:depth])
                        break
                if command is None:
                    findings.append(
                        Finding(
                            rule="unknown-cli-command",
                            doc=doc,
                            line=lineno,
                            message=(
                                f"doc shows CLI command 'viswall {' '.join(words)}' "
                                f"but no such viswall CLI command exists"
                            ),
                        )
                    )
                    continue
                unknown = claimed_flags - flags_by_path[command]
                if unknown:
                    findings.append(
                        Finding(
                            rule="unknown-cli-flag",
                            doc=doc,
                            line=lineno,
                            message=(
                                f"doc shows 'viswall {' '.join(command)}' with "
                                f"unknown flag(s) {sorted(unknown)}"
                            ),
                        )
                    )
    return findings


def check_api_server_claims(
    docs: dict[str, str], service_fastapi: dict[str, str]
) -> list[Finding]:
    """'no API server' claims vs FastAPI apps in the service sources.

    The claimed service is the nearest service name before the claim in
    the same (blank-line-delimited) block.
    """
    findings: list[Finding] = []
    for doc, text in sorted(docs.items()):
        lines = text.splitlines()
        blocks: list[tuple[int, int]] = []  # (start, end) line ranges
        start = 0
        for idx in range(1, len(lines) + 1):
            if idx == len(lines) or not lines[idx].strip():
                if any(lines[start:idx]):
                    blocks.append((start, idx))
                start = idx + 1
        for block_start, block_end in blocks:
            block = lines[block_start:block_end]
            joined = "\n".join(block)
            for m in _NO_API_SERVER_RE.finditer(joined):
                before = joined[: m.start()]
                tokens = _SERVICE_TOKEN_RE.findall(before)
                if not tokens:
                    continue
                service = tokens[-1]
                evidence = service_fastapi.get(service)
                if not evidence:
                    continue
                # line number of the claim inside the block
                line = block_start + before.count("\n") + 1
                findings.append(
                    Finding(
                        rule="no-api-server-claim",
                        doc=doc,
                        line=line,
                        message=(
                            f"doc claims {service} has no API server, but "
                            f"{evidence}"
                        ),
                    )
                )
    return findings


def oracle_doc_claims_vs_source(repo_root: Path) -> list[Finding]:
    docs = load_docs(repo_root, IN_SCOPE_DOC_PATHS)

    main_text = (repo_root / GATEWAY_MAIN_PATH).read_text(encoding="utf-8")
    routers_dir = repo_root / GATEWAY_MAIN_PATH.split("main.py")[0] / "routers"
    router_texts = {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted(routers_dir.glob("*.py"))
    }
    routes = scan.parse_gateway_routes(main_text, router_texts)
    service_texts = _service_texts(repo_root)
    routes += scan.parse_agent_routes(service_texts)

    cli_main = (repo_root / CLI_MAIN_PATH).read_text(encoding="utf-8")
    command_texts = {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted((repo_root / CLI_COMMANDS_DIR).glob("*.py"))
    }
    cli_spec = scan.parse_cli_spec(cli_main, command_texts)

    service_fastapi: dict[str, str] = {}
    for rel, text in service_texts:
        service = Path(rel).parts[1]
        if re.search(r"=\s*FastAPI\(", text) and service not in service_fastapi:
            service_fastapi[service] = f"{rel} defines a FastAPI app"

    return (
        check_doc_paths(docs, routes)
        + check_cli_claims(docs, cli_spec)
        + check_api_server_claims(docs, service_fastapi)
    )


# --------------------------------------------------------------------------
# Oracle C — ENV-VAR DOCUMENTATION vs .env.example / compose / code
# --------------------------------------------------------------------------

def check_env_documentation(
    env_example: str,
    docs: dict[str, str],
    compose_text: str,
    getenv_defaults: dict[str, str],
) -> list[Finding]:
    findings: list[Finding] = []

    example_vars: dict[str, tuple[int, str]] = {}  # var -> (line, value)
    for lineno, line in enumerate(env_example.splitlines(), 1):
        m = _ENV_VALUE_RE.match(line)
        if m:
            example_vars.setdefault(m.group(1), (lineno, m.group(2)))

    interp_defaults, required = scan.parse_compose_env(compose_text)
    compose_env_keys = scan.parse_compose_env_keys(compose_text)
    supported = (
        set(example_vars) | set(interp_defaults) | compose_env_keys | set(getenv_defaults)
    )

    # C1: *_PORT sample values must equal the code default.
    for var, (lineno, value) in sorted(example_vars.items()):
        if var.endswith("_PORT") and var in getenv_defaults:
            if value != getenv_defaults[var]:
                findings.append(
                    Finding(
                        rule="env-port-mismatch",
                        doc=ENV_EXAMPLE_PATH,
                        line=lineno,
                        message=(
                            f"{ENV_EXAMPLE_PATH} documents {var}={value} but the "
                            f"service code default is {var}={getenv_defaults[var]} "
                            f"(os.getenv) — the sample points at the wrong port"
                        ),
                    )
                )

    # C2: documented vars must be referenced by the stack.
    documented: set[tuple[str, int, str]] = set()
    for doc, text in docs.items():
        for lineno, span in scan.backtick_spans(text):
            if _ENV_NAME_SHAPE_RE.match(span) and "_" in span:
                documented.add((doc, lineno, span))
        for lineno, var in scan.md_env_var_names(text):
            documented.add((doc, lineno, var))
    for doc, line, var in sorted(documented):
        if var not in supported:
            findings.append(
                Finding(
                    rule="env-unknown-var",
                    doc=doc,
                    line=line,
                    message=(
                        f"doc documents environment variable {var} but neither "
                        f"{ENV_EXAMPLE_PATH}, {COMPOSE_PATH} nor service code "
                        f"references it"
                    ),
                )
            )

    # C3: compose-required (:?) vars must be documented in .env.example.
    compose_lines = compose_text.splitlines()
    for var in sorted(required):
        if var in example_vars:
            continue
        lineno = next(
            (i for i, text in enumerate(compose_lines, 1) if f"${{{var}:?" in text),
            0,
        )
        findings.append(
            Finding(
                rule="env-required-undocumented",
                doc=COMPOSE_PATH,
                line=lineno,
                message=(
                    f"{COMPOSE_PATH} requires ${var} (no default) but "
                    f"{ENV_EXAMPLE_PATH} does not document it"
                ),
            )
        )
    return findings


def oracle_env_documentation(repo_root: Path) -> list[Finding]:
    env_example = (repo_root / ENV_EXAMPLE_PATH).read_text(encoding="utf-8")
    docs = load_docs(repo_root, ENV_DOC_PATHS)
    compose = (repo_root / COMPOSE_PATH).read_text(encoding="utf-8")
    getenv_defaults = scan.parse_getenv_defaults(_service_texts(repo_root))
    return check_env_documentation(env_example, docs, compose, getenv_defaults)
