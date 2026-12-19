# Viswall Jenkins CI/CD

Pipelines running on the self-hosted Jenkins at `http://10.80.2.251:8081`
(behind the `/jenkins-hook/` relay on the prod host nginx), mirroring the
vidForge setup. They replaced the retired `.github/workflows/ci.yml`,
`deploy.yml` and `sdk.yml` — GitHub remains only the source/PR host
(plus the lightweight `security.yml` gitleaks scan).

| Job | Script path | Purpose |
|---|---|---|
| `viswall-ci` | `ci/jenkins/Jenkinsfile` | PR + main tests: backend (Postgres/Redis sidecars), frontend, OpenAPI/SDK/CLI, plus advisory `e2e` (container-tier smoke suite) and `migrations` (alembic lifecycle) stages. PRs get a `jenkins-ci` commit status; a green main build triggers `viswall-release`. |
| `viswall-release` | `ci/jenkins/Jenkinsfile.release` | buildx-build `api-gateway`, `web-ui`, `sogo`, `dns-service` and push to `ghcr.io/hrohrweck/viswall/*` tagged `sha-<short7>` + `main` (registry `:buildcache`). Triggers `viswall-deploy`. |
| `viswall-deploy` | `ci/jenkins/Jenkinsfile.deploy` | SSH to `viswall-deploy@viswall.webmasters.co.at`, pre-pull the images (retries), run `scripts/deploy.sh <tag> <sha>` (checkout pin, pg_dump backup, apply, health gates, auto-rollback). |
| `viswall-approve` | `ci/jenkins/Jenkinsfile.approve` | `/approve` comment by the PR author self-approves the PR via the vidforge-bot PAT (the "Protect main" ruleset requires 1 approval). |

Webhook: one repo webhook for `push`, `pull_request`, `issue_comment` →
`https://viswall.webmasters.co.at/jenkins-hook/generic-webhook-trigger/invoke?token=<viswall-gwt-token>`.
Jobs are isolated from the vidforge jobs by the dedicated `viswall-gwt-token`
credential (GWT only invokes jobs whose token matches).

Manual runs: trigger `viswall-release` with `GIT_SHA` (empty = main HEAD);
set `SKIP_DEPLOY=true` to build without deploying. `viswall-deploy` can be
run manually with `GIT_SHA` + `IMAGE_TAG` to redeploy an existing tag.

Jenkins credentials used: `viswall-gwt-token` (webhook token),
`viswall-deploy-ssh` (deploy key for the prod server),
`viswall-github-pat` (hrohrweck classic PAT, `repo` + `write:packages` —
commit statuses, GHCR push/pull for this repo's packages).
`viswall-approve` uses the vidforge-bot PAT for PR reviews (approving
hrohrweck-authored PRs with the owner token would be self-approval and
is rejected by GitHub).

## Advisory stages: `e2e` and `migrations` (viswall-ci)

Both stages run after `sdk` on the `build` agent (a JNLP process running
as `sysop` **on the host** 10.80.2.251 — `sh` steps execute directly on
the host with `docker`, `make`, `python3.12`, `node`/`npx`; only the
Jenkins controller itself lives in the `jenkins` container).

- **e2e** (`ci/jenkins/scripts/e2e_tests.sh`): prepares the suite
  environment, then runs the same runner as `make e2e` (default smoke:
  `-m container`). `E2E_CAPABILITIES` (build parameter or env)
  overrides the capability selection.
- **migrations**: throwaway `vw-mig-$TAG` postgres:16 on the CI network,
  then in `viswall-ci-python:3.12` (workdir `/repo/services/api-gateway`,
  `DATABASE_URL` pointed at the sidecar): `alembic upgrade head` →
  `downgrade -1` → `upgrade head` → `alembic check` (zero-diff).

### Advisory policy (do not flip yet)

Both stages are wrapped in
`catchError(buildResult: 'SUCCESS', stageResult: 'FAILURE')`: a failing
stage shows red in the stage view but the build result stays SUCCESS, so
the `jenkins-ci` commit status stays green and merge/deploy is not
blocked. This is deliberate — the smoke suite currently exits 1 because
`test_model_migration_zero_diff` detects **pre-existing model/migration
drift** (`llm_models` provider FK `ondelete`, `ix_mail_aliases_source`
index, `qos_policies` interface FK — documented in a migration docstring
as deferred "todo 21"). That is a known product defect, not a test or
pipeline bug. **Flip the stages to gating (remove the `catchError`) only
after that drift is fixed.**

### Artifacts

- e2e: `tests/e2e/runs/**` is archived after every attempt
  (`allowEmptyArchive: true`) — `report.md`, `junit.xml`, `console.log`,
  `defects/`, `artifacts/`, captured service logs, web-playwright traces.
- migrations: `tests/e2e/runs/migrations-lifecycle.log` (full alembic
  chain output including the drift diff), archived even on failure.

### Caches (outside the wiped workspace)

`checkout` uses `WipeWorkspace` and the build ends with `cleanWs()`, so
nothing may be cached inside the job workspace. All caches live in the
agent user's `$HOME`, which persists across builds:

| Cache | Path | Filled by |
|---|---|---|
| pip | `$HOME/.cache/pip` (`PIP_CACHE_DIR`) | e2e script venv bootstrap |
| e2e venv | `tests/e2e/.venv` is recreated only when missing; deps installed only when `pytest`/`yaml`/`httpx` are unimportable | e2e script |
| npm | `$HOME/.npm-cache` (`NPM_CACHE_DIR`) | e2e script (skipped when the frontend stage already ran `npm ci` in the workspace) |
| Playwright browsers | `$HOME/.cache/ms-playwright` (`PLAYWRIGHT_BROWSERS_PATH`) | e2e script downloads Chromium **only when the binary the pinned `@playwright/test` expects is missing** |
| Docker images/layers | host docker cache | e2e compose `--build` (first run builds minutes, later runs reuse cache); `viswall-ci-python:3.12` rebuilt per build (layer-cached) |

### Measured budget (local dry-run on the identical toolchain, 2026-12-19)

- migrations: full chain 5 s (21 upgrades + downgrade + re-upgrade +
  `alembic check`); with the throwaway postgres boot the stage is ~30 s.
  The chain exits non-zero on the known drift (measured exit 255), which
  `catchError` converts to a red stage without failing the build.
- e2e smoke: 52 s end-to-end locally with warm caches (docker build cache
  hit, venv/npm/Chromium all cached; stack boot + 57 tests in 25 s).
  On a cold agent expect the image builds to dominate — order of 10–15
  min for the first run; `docker` layer cache makes later runs fast.
  No browser download was needed with `PLAYWRIGHT_BROWSERS_PATH` warm.
- Both stages fit the pipeline `timeout(60 MINUTES)` with headroom:
  backend+frontend+sdk (~20 min observed in CI) + cold e2e + migrations
  stays well under it. The e2e stage is the flex point.
