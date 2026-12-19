"""Extraction primitives for the docs oracle lane.

Single owner of "how do we read doc claims and source-of-truth facts out
of files": markdown scanning (fenced blocks, backtick spans, sections,
env-style assignments) and deterministic offline parsers for compose
services/variables, FastAPI routes and the typer CLI tree. The rules
that judge these facts live in oracles.py; this module only extracts.

Everything here is regex/AST only — no imports of the code under test,
no network, no execution — so the same input always yields the same
output.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Finding:
    """One deterministic doc weakness: rule, doc file, line, message."""

    rule: str
    doc: str
    line: int
    message: str


@dataclass(frozen=True)
class Route:
    """One API route (gateway or agent): HTTP method + path."""

    method: str
    path: str


@dataclass(frozen=True)
class CliCommand:
    """One viswall CLI command path (e.g. ("firewall", "create")) + flags."""

    path: tuple[str, ...]
    flags: frozenset[str]


# Filesystem roots: a "/x/y" token starting with one of these is a file
# path in a doc, not an API endpoint claim.
FS_ROOT_SEGMENTS = frozenset(
    {
        "opt", "etc", "var", "usr", "home", "tmp", "root", "proc",
        "sys", "dev", "run", "backup", "srv", "mnt", "media", "lib",
        "bin", "sbin", "data",
    }
)

HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")

_INTERP_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::([-+?]{1,2})([^}]*))?\}")
_SERVICE_KEY_RE = re.compile(r"^  ([a-z][a-z0-9_-]*):\s*(?:#.*)?$")
_COMPOSE_ENV_KEY_RE = re.compile(r"^\s+([A-Z][A-Z0-9_]*):\s", re.MULTILINE)
_GATEWAY_INCLUDE_RE = re.compile(
    r"include_router\(\s*(\w+)\.router\s*,\s*prefix=\"([^\"]+)\""
)
_ROUTE_DECOR_RE = re.compile(
    r"@(?:app|router)\.(get|post|put|patch|delete)\(\s*\"([^\"]+)\""
)
_GETENV_DEFAULT_RE = re.compile(
    r"os\.getenv\(\s*\"([A-Z][A-Z0-9_]*)\"\s*,\s*\"([^\"]*)\"\s*\)"
)
_MD_ENV_VAR_RE = re.compile(r"^(?:export\s+|#\s*)?([A-Z][A-Z0-9_]*_+[A-Z0-9_]*)=")
_HEADING_RE = re.compile(r"^#{1,6}\s")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")


# --------------------------------------------------------------------------
# Markdown scanning
# --------------------------------------------------------------------------

def fenced_lines(text: str) -> list[tuple[int, str]]:
    """Lines inside triple-backtick fences, backslash continuations joined.

    Returns (line number of the first physical line, the fence content
    with one logical line per "\n") — ASCII diagrams and non-bash fences
    are included; callers filter.
    """
    out: list[tuple[int, str]] = []
    in_fence = False
    start: int | None = None
    buffer = ""
    for lineno, raw in enumerate(text.splitlines(), 1):
        if raw.strip().startswith("```"):
            if in_fence and buffer:
                out.append((start, buffer))
            in_fence = not in_fence
            buffer, start = "", None
            continue
        if not in_fence:
            continue
        if start is None:
            start = lineno
        if raw.rstrip().endswith("\\"):
            buffer += raw.rstrip()[:-1] + " "
        else:
            buffer += raw + "\n"
    if in_fence and buffer and start is not None:
        out.append((start, buffer))
    return out


def backtick_spans(text: str) -> list[tuple[int, str]]:
    """Inline code spans: (line number, span content) pairs."""
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        out.extend((lineno, m.group(1)) for m in _BACKTICK_RE.finditer(line))
    return out


def section_of(text: str, line: int) -> str:
    """The markdown section (heading-bounded) containing 1-based `line`."""
    lines = text.splitlines()
    start = 0
    for idx in range(min(line, len(lines)) - 1, -1, -1):
        if _HEADING_RE.match(lines[idx]):
            start = idx
            break
    end = len(lines)
    for idx in range(start + 1, len(lines)):
        if _HEADING_RE.match(lines[idx]):
            end = idx
            break
    return "\n".join(lines[start:end])


def md_env_var_names(text: str) -> list[tuple[int, str]]:
    """Env-style VAR= / `# VAR=` / `export VAR=` names in fenced blocks.

    Names must carry at least one underscore (the env-var convention), so
    scratch shell variables (STAMP, BK, ...) are not env documentation.
    """
    names: list[tuple[int, str]] = []
    for lineno, content in fenced_lines(text):
        for line in content.split("\n"):
            m = _MD_ENV_VAR_RE.match(line.strip())
            if m:
                names.append((lineno, m.group(1)))
    return names


# --------------------------------------------------------------------------
# Compose parsing
# --------------------------------------------------------------------------

def parse_compose_services(compose_text: str) -> dict[str, int]:
    """Uncommented service keys (2-space indent, inside `services:`)."""
    services: dict[str, int] = {}
    in_services = False
    for lineno, line in enumerate(compose_text.splitlines(), 1):
        if re.match(r"^services:\s*$", line):
            in_services = True
            continue
        if in_services and line and not line[0].isspace():
            in_services = False  # next top-level key (volumes:, networks:, ...)
            continue
        if not in_services:
            continue
        m = _SERVICE_KEY_RE.match(line)
        if m:
            services[m.group(1)] = lineno
    return services


def parse_compose_env(compose_text: str) -> tuple[dict[str, str | None], set[str]]:
    """Interpolation refs: (var -> default-or-None, required `:?` vars).

    `${VAR:-def}` -> default "def" (may be empty); `${VAR:?msg}` ->
    required; `${VAR}` / `${VAR:+x}` -> no default.
    """
    defaults: dict[str, str | None] = {}
    required: set[str] = set()
    for m in _INTERP_RE.finditer(compose_text):
        var, op, value = m.group(1), m.group(2), m.group(3)
        if var in defaults or var in required:
            continue
        if op and op.startswith("?"):
            required.add(var)
        elif op and op.startswith("-"):
            defaults[var] = value or ""
        else:
            defaults[var] = None
    return defaults, required


def parse_compose_env_keys(compose_text: str) -> set[str]:
    """Uppercase `environment:` mapping keys (vars the stack supports)."""
    return set(_COMPOSE_ENV_KEY_RE.findall(compose_text))


# --------------------------------------------------------------------------
# Route and CLI parsing
# --------------------------------------------------------------------------

def parse_gateway_routes(main_text: str, router_texts: dict[str, str]) -> list[Route]:
    """Gateway routes: include_router prefixes + @router decorators,
    plus @app routes from the app module itself."""
    routes: list[Route] = []
    for m in _GATEWAY_INCLUDE_RE.finditer(main_text):
        module, prefix = m.group(1), m.group(2)
        router_text = router_texts.get(module, "")
        for r in _ROUTE_DECOR_RE.finditer(router_text):
            routes.append(Route(r.group(1).upper(), prefix + r.group(2)))
    for r in _ROUTE_DECOR_RE.finditer(main_text):
        routes.append(Route(r.group(1).upper(), r.group(2)))
    return routes


def parse_agent_routes(texts: list[tuple[str, str]]) -> list[Route]:
    """Agent routes: @app/@router decorators in service sources."""
    routes: list[Route] = []
    for _name, text in texts:
        for r in _ROUTE_DECOR_RE.finditer(text):
            routes.append(Route(r.group(1).upper(), r.group(2)))
    return routes


def parse_getenv_defaults(texts: list[tuple[str, str]]) -> dict[str, str]:
    """os.getenv("VAR", "default") values; first occurrence wins."""
    defaults: dict[str, str] = {}
    for _name, text in texts:
        for m in _GETENV_DEFAULT_RE.finditer(text):
            var, value = m.group(1), m.group(2)
            if var not in defaults:
                defaults[var] = value
    return defaults


def _option_flags(func: ast.FunctionDef) -> set[str]:
    """Long flags declared via typer.Option inside a command function."""
    flags: set[str] = set()
    for node in ast.walk(func):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "Option" or not (
            isinstance(node.func.value, ast.Name) and node.func.value.id == "typer"
        ):
            continue
        args = list(node.args) + [kw.value for kw in node.keywords if kw.value]
        for arg in args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                for part in arg.value.split("/"):
                    if part.startswith("--"):
                        flags.add(part)
    return flags


def _command_defs(tree: ast.Module) -> list[tuple[str, set[str]]]:
    """Module-level @<var>.command functions -> (command name, flags)."""
    commands: list[tuple[str, set[str]]] = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
                continue
            if dec.func.attr != "command":
                continue
            name: str | None = None
            if dec.args and isinstance(dec.args[0], ast.Constant):
                if isinstance(dec.args[0].value, str):
                    name = dec.args[0].value
            for kw in dec.keywords:
                if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                    name = str(kw.value.value)
            if name is None:
                name = node.name.replace("_", "-")
            commands.append((name, _option_flags(node)))
    return commands


def parse_cli_spec(main_text: str, command_texts: dict[str, str]) -> set[CliCommand]:
    """The viswall CLI command tree from the typer sources.

    `app.add_typer(<mod>_app, name="group")` in main.py ties the commands
    of commands/<mod>.py to the `<group> <command>` path; commands on
    main.py's own app are top-level.
    """
    main_tree = ast.parse(main_text)
    groups: dict[str, str] = {}
    for node in ast.walk(main_tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "add_typer" or not node.args:
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Name) and arg.id.endswith("_app"):
            module = arg.id[: -len("_app")]
            for kw in node.keywords:
                if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                    groups[module] = str(kw.value.value)
    commands: set[CliCommand] = set()
    for name, flags in _command_defs(main_tree):
        commands.add(CliCommand((name,), frozenset(flags)))
    for module, text in command_texts.items():
        group = groups.get(module)
        if group is None:
            continue  # not wired into the CLI entrypoint
        for name, flags in _command_defs(ast.parse(text)):
            commands.add(CliCommand((group, name), frozenset(flags)))
    return commands


def service_python_files(services_dir: Path) -> list[Path]:
    """All service python sources except their own tests, sorted."""
    return sorted(
        path
        for path in services_dir.rglob("*.py")
        if "tests" not in path.relative_to(services_dir).parts
    )
