"""SOGo container entrypoint: config rendering and cross-file consistency.

The entrypoint renders sogo.conf.template via a sed substitution list and
requires SOGO_DB_PASS. These tests run that real rendering (extracted from
the entrypoint script) and pin the values the rest of the stack relies on:
the SQL view name must match the migrations that create `sogo_user_view`,
and the SOGo port must match the nginx upstream (`sogo:20000`).
"""
from __future__ import annotations

import re
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent.parent
ENTRYPOINT = (SERVICE_DIR / "entrypoint.sh").read_text(encoding="utf-8")
TEMPLATE = (SERVICE_DIR / "sogo.conf.template").read_text(encoding="utf-8")
REPO_ROOT = SERVICE_DIR.parent.parent

FULL_ENV = {
    "SOGO_DB_HOST": "pg.example",
    "SOGO_DB_NAME": "viswall",
    "SOGO_DB_USER": "sogo",
    "SOGO_DB_PASS": "s3cret-pass",
    "SOGO_TIMEZONE": "Europe/Vienna",
    "SOGO_SERVER_URL": "viswall.example.com",
}

SED_EXPR = re.compile(r'-e\s+"s\|([^|]+)\|([^|]*)\|g"')


def entrypoint_defaults() -> dict[str, str]:
    """The `${VAR:=default}` assignments from the entrypoint, in order."""
    return {
        var: default
        for var, default in re.findall(
            r':\s*"\s*\$\{([A-Z_]+):=([^}]*)\}"', ENTRYPOINT
        )
    }


def render(env: dict[str, str]) -> str:
    """Shell semantics: `${VAR:=default}` sets unset vars, then sed applies."""
    merged = {**entrypoint_defaults(), **{k: v for k, v in env.items() if v != ""}}
    rendered = TEMPLATE
    for pattern, replacement in SED_EXPR.findall(ENTRYPOINT):
        literal = pattern.replace("\\$", "$")
        var = re.search(r"\$\{([A-Z_]+)\}", literal).group(1)
        rendered = rendered.replace(literal, merged.get(var, ""))
    return rendered


def test_full_env_renders_without_placeholders():
    rendered = render(FULL_ENV)

    assert "${SOGO_" not in rendered
    assert FULL_ENV["SOGO_DB_PASS"] in rendered
    assert FULL_ENV["SOGO_TIMEZONE"] in rendered
    assert FULL_ENV["SOGO_SERVER_URL"] in rendered


def test_defaults_match_the_entrypoint_for_unset_optionals():
    defaults = entrypoint_defaults()
    assert defaults == {
        "SOGO_DB_HOST": "postgres",
        "SOGO_DB_NAME": "viswall",
        "SOGO_DB_USER": "viswall",
        "SOGO_TIMEZONE": "UTC",
        "SOGO_SERVER_URL": "mail.example.com",
    }

    rendered = render({"SOGO_DB_PASS": "s3cret-pass"})
    assert "postgres" in rendered
    assert "UTC" in rendered
    assert "mail.example.com" in rendered
    assert "${SOGO_" not in rendered


def test_sogo_db_pass_is_a_required_variable():
    assert "${SOGO_DB_PASS:?SOGO_DB_PASS is required}" in ENTRYPOINT


def test_every_template_placeholder_is_covered_by_the_sed_list():
    placeholders = set(re.findall(r"\$\{([A-Z_]+)\}", TEMPLATE))
    covered = set(re.findall(r"-e\s+\"s\|\\\$\{([A-Z_]+)\}\|", ENTRYPOINT))

    assert placeholders <= covered, f"uncovered placeholders: {placeholders - covered}"


def test_view_url_targets_sogo_user_view_created_by_the_migrations():
    rendered = render(FULL_ENV)
    view_url = re.search(r'viewURL = "postgresql://[^"]+/([a-z_]+)"', rendered)
    assert view_url is not None, "template lost its SOGoUserSources view"

    view_name = view_url.group(1)
    assert view_name == "sogo_user_view"

    migrations = (REPO_ROOT / "services" / "api-gateway" / "migrations" / "versions").glob(
        "*.py"
    )
    creators = [
        path
        for path in migrations
        if re.search(rf"CREATE (?:OR REPLACE )?VIEW {view_name}\b", path.read_text(encoding="utf-8"))
    ]
    assert creators, f"no migration creates the view '{view_name}' the template points at"


def test_sogo_port_matches_the_nginx_upstream():
    rendered = render(FULL_ENV)
    port = re.search(r"WOPort = (\d+)", rendered)
    assert port is not None

    nginx_template = (
        REPO_ROOT / "deployments" / "docker" / "nginx" / "nginx.conf.template"
    ).read_text(encoding="utf-8")
    assert f"server sogo:{port.group(1)};" in nginx_template
