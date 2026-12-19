# Docs oracle lane (capability `docs`)

Deterministic, offline checks that the documentation users actually read
stays consistent with the shipped configuration, plus the execution
guard for documented commands. No network, no LLM, no stack: the same
docs always produce the same findings.

## Running

```bash
make e2e CAPABILITIES=docs                       # via the runner (no stack)
tests/e2e/.venv/bin/python -m pytest tests/e2e/docs -v
tests/e2e/.venv/bin/python -m pytest tests/e2e -q -m "not container and not vm"
```

All tests carry the `docs` marker (capability + tier — one name in
`pytest.ini`), so `--capabilities docs` keeps exactly this lane.

## The three oracles (`oracles.py`, exactly three — capped)

**A — TESTED-FLOW → DOCUMENTED-COMMAND** (`oracle_tested_flow_documented`)

1. Every capability in `tests/e2e/manifest.yaml` must be mentioned
   (word-bounded, case-insensitive, via its alias set — see
   `CAPABILITY_ALIASES`) in at least one in-scope doc; a tested flow
   with no documentation is a finding.
2. Every "uncomment the `X` block in docker-compose.yml" instruction in
   the in-scope docs must reference a service the compose file actually
   has commented out; an instruction to uncomment an already-defined
   (enabled / profile-gated) service is stale.

**B — DOC-CLAIMED ENDPOINTS / CLI FLAGS / ABSENCE CLAIMS vs SOURCE OF TRUTH** (`oracle_doc_claims_vs_source`)

Source of truth (offline, deterministic — chosen because
`scripts/export_openapi.py` needs the api-gateway's full dependency tree
and no `openapi.json` is checked in, it is gitignored): a regex parse of
`services/api-gateway/main.py` (`include_router` prefixes) +
`routers/*.py` (`@router` decorators) for gateway routes, `@app/@router`
decorators across `services/*/` for agent routes, and an AST parse of
`sdk/cli/viswall_cli` for the typer command tree.

1. A path claimed in a doc (backtick span, fenced-line token, or a
   "METHOD /path" mention) must match a route: digit segments match
   `{param}` segments, gateway routes also answer under their
   `/api/v1`-stripped form, and a standalone path that is a prefix of
   some route counts as a mention, not a claim. Filesystem-rooted
   tokens (`/opt/…`, `/data/…`) and wildcard/dotted segments are not
   endpoint claims.
2. A fenced `viswall …` command line must resolve to a known CLI
   command with only flags that command declares.
3. A "no API server" claim about a service whose sources define a
   FastAPI app is stale.

**C — ENV-VAR DOCUMENTATION vs .env.example / compose / code** (`oracle_env_documentation`)

Doc scope: `README.md`, `AGENTS.md` and
`deployments/docker/.env.example` (the migration plans document one-off
migration variables — out of scope).

1. For `*_PORT` variables, the `.env.example` sample value must equal
   the service code default (`os.getenv("VAR", "…")`).
2. A variable documented in README/AGENTS (backticked uppercase
   identifier, or a fenced `VAR=` / `export VAR=` line) must be
   referenced by `docker-compose.yml` or service code.
3. Every compose-required (`${VAR:?…}`) variable must be documented in
   `.env.example`.

## Execution allowlist guard (`allowlist.py` + `allowlist.yaml`)

The oracles never execute commands. `assert_command_allowed(cmd)` /
`run_allowlisted_command(cmd)` are the only guarded path: they raise
(never skip) on destructive (`never_execute` patterns — includes
`docker compose up`, `alembic downgrade`, the migration/rollback
scripts) and non-allowlisted commands, and refuse to execute outside a
disposable stack environment (`E2E_API_URL` + `E2E_RUN_DIR` both set;
a docs-only runner run sets only `E2E_RUN_DIR` and can execute
nothing).

Detection rule: `find_unwarned_destructive_ops(docs)` reports a doc
that presents a destructive operation (`destructive_in_docs` in
`allowlist.yaml`) in a fenced block without a warning from
`warning_keywords` in its section. `docker compose up` is deliberately
not in that set: deployment docs legitimately present it (the guard
still never executes it).

## Defect entries

Each real-docs test writes one `E2E-docs-<nnn>` markdown entry (stable
ID per test node id, update-in-place on re-run) via
`reporting/defect_writer.write()`: under `$E2E_RUN_DIR/defects/` when
the runner exported it, else under the gitignored default
`tests/e2e/runs/docs/` — plain offline runs never dirty tracked files.
Each entry references a JSON findings artifact under
`<run_dir>/docs-findings/`, carries the exact single-test repro
command, and uses `E2E_STACK_ID`/`E2E_COMMIT` as the stack (else
"offline").

## Layout

| File | Purpose |
|---|---|
| `scan.py` | Extraction primitives: markdown/fence/backtick/section scanning, compose/router/CLI/getenv parsing |
| `oracles.py` | The three oracles (repo wrappers + pure check functions) |
| `allowlist.py` / `allowlist.yaml` | Execution guard + destructive-op-in-docs detection |
| `defects.py` | Findings → `E2E-docs-*` defect entries |
| `test_doc_oracles.py` | TDD tests: fixture red-cases, real-docs detection, guard, emission |

When a documented defect is fixed in the docs, the matching seeded
assertion in `test_doc_oracles.py` fails — remove that assertion (the
defect entry then stops being written; the writer keeps the file and
its status can move to `refixed` by editing it).
