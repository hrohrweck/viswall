#!/usr/bin/env bash
# Viswall server-side deploy: pin checkout, back up DB, pull prebuilt GHCR images,
# restart the stack, health-gate, and roll back to the last good tag on failure.
#
# Usage: ./scripts/deploy.sh [--allow-migrations] <tag> <sha>
#   e.g. ./scripts/deploy.sh sha-abc1234 abc1234567890abcdef1234567890abcdef1234
#
# Invoked by .github/workflows/deploy.yml over SSH. Can also be run manually
# from the server checkout. See docs/DEPLOYMENT.md.
set -euo pipefail

ALLOW_MIGRATIONS=0
_ARGS=()
for _arg in "$@"; do
    case "$_arg" in
        --allow-migrations) ALLOW_MIGRATIONS=1 ;;
        *) _ARGS+=("$_arg") ;;
    esac
done
TAG="${_ARGS[0]:?usage: deploy.sh [--allow-migrations] <tag> <sha>}"
SHA="${_ARGS[1]:?usage: deploy.sh [--allow-migrations] <tag> <sha>}"

DEPLOY_DIR="${DEPLOY_DIR:-/opt/viswall}"        # repo checkout on the server
COMPOSE_DIR="$DEPLOY_DIR/deployments/docker"
PUBLIC_HEALTH_URL="${PUBLIC_HEALTH_URL:-https://viswall.webmasters.co.at/}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-300}"         # seconds per health gate
BACKUP_DIR="${BACKUP_DIR:-$COMPOSE_DIR/backups}"
KEEP_BACKUPS=10
LAST_GOOD_FILE="$COMPOSE_DIR/.last-good-tag"
MIGRATION_MARKER="$DEPLOY_DIR/.migrations-this-deploy"   # set on --allow-migrations deploys; disables auto-rollback while present

# Re-exec from a stable path: step 1 checks out a different commit, which would
# otherwise swap this script's file while bash is still reading it.
if [ "${VISWALL_DEPLOY_REEXEC:-}" != "1" ]; then
    _stable="${XDG_CACHE_HOME:-$HOME/.cache}/viswall/deploy.sh"
    mkdir -p "$(dirname "$_stable")"
    cp "$0" "$_stable"
    VISWALL_DEPLOY_REEXEC=1 exec "$_stable" "$@"
fi

log() { echo "[deploy] $*"; }

COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml ${COMPOSE_EXTRA_FILES:-}"
# mail-service sits behind the "mail" compose profile but IS enabled in
# production (Exim/Dovecot carry live mail), so stack apply and rollback
# must include that profile. pull stays profile-less: mail-service has no
# prebuilt image (it builds locally) and third-party pulls are unaffected.
COMPOSE_UP="$COMPOSE --profile mail"

cd "$COMPOSE_DIR"

# ---------------------------------------------------------------------------
# 1. Pin the server checkout to the deployed commit.
#    shared/ is bind-mounted read-only into api-gateway and must match the
#    code baked into the image; compose files and this script also live here.
# ---------------------------------------------------------------------------
log "Syncing checkout to $SHA"
git -C "$DEPLOY_DIR" fetch origin main
if git -C "$DEPLOY_DIR" cat-file -e "$SHA^{commit}" 2>/dev/null; then
    git -C "$DEPLOY_DIR" reset --hard "$SHA"
else
    # No origin/main fallback: the pushed images were built from $SHA, nothing else.
    log "FAIL: release SHA $SHA not found on origin"
    exit 2
fi

# ---------------------------------------------------------------------------
# 2. Database backup (before api-gateway startup runs alembic migrations).
# ---------------------------------------------------------------------------
mkdir -p "$BACKUP_DIR"
if docker compose -f docker-compose.yml ps --services --filter status=running | grep -qx postgres; then
    log "Dumping postgres backup"
    docker compose -f docker-compose.yml exec -T postgres \
        pg_dump -U viswall viswall \
        | gzip > "$BACKUP_DIR/viswall-$(date +%Y%m%d-%H%M%S).sql.gz" \
        || { log "FAIL: pg_dump failed — aborting without a fresh backup"; exit 2; }
    ls -1t "$BACKUP_DIR"/viswall-*.sql.gz 2>/dev/null | tail -n +"$((KEEP_BACKUPS + 1))" | xargs -r rm -f
else
    log "postgres not running — skipping backup"
fi

# ---------------------------------------------------------------------------
# 3. Pull the tagged images and apply.
#    VISWALL_SKIP_PULL=1 skips this (deploy-sim pre-pulls images itself).
# ---------------------------------------------------------------------------
if [ "${VISWALL_SKIP_PULL:-0}" != "1" ]; then
    log "Pulling images for tag $TAG"
    VISWALL_TAG="$TAG" $COMPOSE pull
fi

# ---------------------------------------------------------------------------
# 3.5 Migration gate: the api-gateway CMD runs `alembic upgrade head` on
#     startup, so `up` with a migration-bearing image mutates the DB before
#     any health gate can judge it — and an OLD image against a newer-schema
#     DB cannot even start (alembic "Can't locate revision", gunicorn never
#     execs), which is why auto-rollback is disabled while the schema is
#     ahead. The gate therefore stops the deploy BEFORE up unless the
#     operator passes --allow-migrations, and a marker records that state.
#     Unreadable revisions fail closed: both empty → proceed; anything else
#     unequal → migration-bearing.
# ---------------------------------------------------------------------------
db_revision="$(VISWALL_TAG="$TAG" $COMPOSE exec -T postgres psql -U viswall -d viswall -tc "SELECT version_num FROM alembic_version" 2>/dev/null | tr -d '[:space:]' || true)"
image_heads="$(VISWALL_TAG="$TAG" $COMPOSE run --rm --no-deps api-gateway python -m alembic heads 2>/dev/null | grep -E '^[0-9a-f]' | head -1 | cut -d' ' -f1 || true)"

if [ "$db_revision" != "$image_heads" ]; then
    if [ "$ALLOW_MIGRATIONS" != "1" ]; then
        log "FAIL: deploy carries DB migrations; rerun with --allow-migrations"
        exit 2
    fi
    log "Migration-bearing deploy allowed (--allow-migrations): auto-rollback disabled while the schema is ahead"
    echo "$TAG" > "$MIGRATION_MARKER"
fi

log "Applying stack at tag $TAG"
VISWALL_TAG="$TAG" $COMPOSE_UP up -d --remove-orphans

# ---------------------------------------------------------------------------
# 4. Health gates.
# ---------------------------------------------------------------------------
api_healthy() {
    docker compose -f docker-compose.yml exec -T api-gateway python3 -c "
import sys, urllib.request
try:
    urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5)
except Exception:
    sys.exit(1)
" 2>/dev/null
}

public_healthy() {
    curl -fsS --max-time 10 "$PUBLIC_HEALTH_URL" > /dev/null 2>&1
}

wait_for() {
    # wait_for <name> <check-cmd...>
    local name="$1"; shift
    local deadline=$((SECONDS + HEALTH_TIMEOUT))
    while [ "$SECONDS" -lt "$deadline" ]; do
        if "$@"; then
            log "$name is healthy"
            return 0
        fi
        sleep 5
    done
    log "FAIL: $name did not become healthy within ${HEALTH_TIMEOUT}s"
    return 1
}

rollback() {
    if [ -f "$MIGRATION_MARKER" ]; then
        log "MIGRATION-BEARING DEPLOY: auto-rollback disabled (schema is ahead of the rolled-back image)"
        log "Runbook: re-deploy the SAME NEW tag, or manually reset the DB alembic_version before any rollback."
        exit "${1:-1}"
    fi
    if [ -f "$LAST_GOOD_FILE" ]; then
        OLD_TAG="$(cat "$LAST_GOOD_FILE")"
        log "Rolling back to $OLD_TAG"
        VISWALL_TAG="$OLD_TAG" $COMPOSE_UP up -d --remove-orphans
    else
        # First deploy with no known-good tag: leave the stack as-is rather
        # than taking a live site down; an operator investigates from here.
        log "No .last-good-tag recorded — leaving current state in place"
    fi
    # Exit codes distinguish why: 1 = health gate, 3 = regression suite (the
    # remote wrapper must NOT retry a rolled-back deploy — the outcome is
    # deterministic and retrying would put the bad version live again);
    # 2 = pre-flight abort (unknown SHA / failed backup) before any server
    # state changed.
    exit "${1:-1}"
}

wait_for "api-gateway /health" api_healthy || rollback
wait_for "public URL $PUBLIC_HEALTH_URL" public_healthy || rollback

# ---------------------------------------------------------------------------
# 4.5 Post-deploy regression suite (read-only API checks).
#     Runs BEFORE .last-good-tag is updated, so a failure rolls back to the
#     previous known-good tag. Credentials come from the environment or
#     deployments/docker/.env; with no credentials configured the suite is
#     skipped (config gap, not a regression — documented in
#     tests/post_deploy/README.md).
# ---------------------------------------------------------------------------
smoke_env_var() {
    # smoke_env_var <NAME> — value from the environment, else from .env
    # (quotes stripped the way docker compose parses .env values).
    local name="$1" value=""
    value="${!name:-}"
    if [ -z "$value" ] && [ -f .env ]; then
        value="$(sed -n "s/^${name}=//p" .env | head -1)"
        case "$value" in
            \"*\") value="${value#\"}"; value="${value%\"}" ;;
            \'*\') value="${value#\'}"; value="${value%\'}" ;;
        esac
    fi
    printf '%s' "$value"
}

SMOKE_USER="$(smoke_env_var SMOKE_USERNAME)"
SMOKE_PASS="$(smoke_env_var SMOKE_PASSWORD)"
if [ -n "$SMOKE_USER" ] && [ -n "$SMOKE_PASS" ]; then
    log "Running post-deploy regression suite against $PUBLIC_HEALTH_URL"
    if SMOKE_BASE_URL="$PUBLIC_HEALTH_URL" SMOKE_USERNAME="$SMOKE_USER" SMOKE_PASSWORD="$SMOKE_PASS" \
        python3 "$DEPLOY_DIR/tests/post_deploy/smoke.py"; then
        log "Post-deploy regression suite passed"
    else
        log "FAIL: post-deploy regression suite failed for $TAG"
        rollback 3
    fi
else
    log "WARNING: SMOKE_USERNAME/SMOKE_PASSWORD not configured — skipping post-deploy regression suite (see tests/post_deploy/README.md)"
fi

# ---------------------------------------------------------------------------
# 5. Success: record the known-good tag, tidy up.
# ---------------------------------------------------------------------------
echo "$TAG" > "$LAST_GOOD_FILE"
rm -f "$MIGRATION_MARKER"
docker image prune -f > /dev/null 2>&1 || true
log "Deployed $TAG ($SHA) successfully"
