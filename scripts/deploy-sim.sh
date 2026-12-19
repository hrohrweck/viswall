#!/usr/bin/env bash
# Deploy-simulation harness (issue #106): exercise scripts/deploy.sh — Harbor
# image pull, DB backup, stack apply, health gates, rollback — against a
# disposable target (titan) instead of production.
#
# Usage:
#   scripts/deploy-sim.sh <tag> <sha> [--rollback-drill]
#
# The happy path deploys <tag> to the sim target and expects exit 0. With
# --rollback-drill the harness runs a second deploy whose public health gate
# points at a closed port, so deploy.sh must roll back to the last good tag
# and exit non-zero — the drill asserts exactly that.
#
# Env:
#   SIM_TARGET      SSH target of the disposable host (default sysop@10.80.2.253)
#   SIM_DEPLOY_DIR  checkout dir on the target (default /opt/viswall-sim)
#   SIM_REGISTRY    registry path for the sim images
#                   (default harbor.webmasters.co.at/apps/viswall-sim)
#   SIM_HEALTH_URL  "public" health URL on the target
#                   (default http://127.0.0.1:8088/ — the web-ui port)
#   SIM_REPO        git URL the target clones (default the public GitHub repo)
#   GHCR_PREFIX     source images (default ghcr.io/hrohrweck/viswall)
#   HARBOR_USER / HARBOR_PASS   robot credentials with push/pull on the sim
#                   project (required — push happens here, pull on the target)
#
# The target needs: docker + compose plugin, git, and outbound network to
# GitHub + the registry. deploy.sh itself is the only thing being exercised —
# the harness never patches it.
set -euo pipefail

TAG="${1:?usage: deploy-sim.sh <tag> <sha> [--rollback-drill]}"
SHA="${2:?usage: deploy-sim.sh <tag> <sha> [--rollback-drill]}"
DRILL="${3:-}"
[ "${3:-}" = "--rollback-drill" ] && DRILL="--rollback-drill"

SIM_TARGET="${SIM_TARGET:-sysop@10.80.2.253}"
SIM_TARGET_USER="${SIM_TARGET%%@*}"
SIM_DEPLOY_DIR="${SIM_DEPLOY_DIR:-/home/$SIM_TARGET_USER/viswall-sim}"
SIM_REGISTRY="${SIM_REGISTRY:-harbor.webmasters.co.at/apps/viswall-sim}"
SIM_HEALTH_URL="${SIM_HEALTH_URL:-http://127.0.0.1:8088/}"
SIM_REPO="${SIM_REPO:-https://github.com/hrohrweck/viswall.git}"
GHCR_PREFIX="${GHCR_PREFIX:-ghcr.io/hrohrweck/viswall}"

: "${HARBOR_USER:?HARBOR_USER required (e.g. robot\$apps+ci)}"
: "${HARBOR_PASS:?HARBOR_PASS required}"

log() { echo "[deploy-sim] $*"; }
die() { echo "[deploy-sim] FATAL: $*" >&2; exit 1; }

SERVICES=(api-gateway web-ui sogo dns-service firewall-service vpn-service node-agent)

sim_ssh() { ssh -o BatchMode=yes -o ServerAliveInterval=30 "$SIM_TARGET" "$@"; }

# --- 1. local sanity ---------------------------------------------------------
command -v docker >/dev/null || die "docker required locally (image retag/push)"
if [ "$DRILL" != "--rollback-drill" ]; then
    for svc in "${SERVICES[@]}"; do
        docker manifest inspect "$GHCR_PREFIX/$svc:$TAG" >/dev/null 2>&1 \
            || die "$GHCR_PREFIX/$svc:$TAG not found on the source registry"
    done
fi

# --- 2. push the sim images to Harbor (skipped for the rollback drill — it
#        redeploys the previous tag, which is already there) -------------------
SIM_DRILL_TAG="sim-drill-$(date +%Y%m%d%H%M%S)"

if [ "$DRILL" != "--rollback-drill" ]; then
    log "logging into $SIM_REGISTRY as $HARBOR_USER"
    printf '%s' "$HARBOR_PASS" | docker login "$SIM_REGISTRY" \
        --username "$HARBOR_USER" --password-stdin
    for svc in "${SERVICES[@]}"; do
        src="$GHCR_PREFIX/$svc:$TAG"
        dst="$SIM_REGISTRY/$svc:$TAG"
        log "mirror $src -> $dst"
        docker pull -q "$src" >/dev/null
        docker tag "$src" "$dst"
        docker push -q "$dst" >/dev/null
        docker tag "$src" "$SIM_REGISTRY/$svc:$SIM_DRILL_TAG"
        docker push -q "$SIM_REGISTRY/$svc:$SIM_DRILL_TAG" >/dev/null
    done
else
    log "drill mode: mirroring images under $SIM_DRILL_TAG"
    printf '%s' "$HARBOR_PASS" | docker login "$SIM_REGISTRY" \
        --username "$HARBOR_USER" --password-stdin
    for svc in "${SERVICES[@]}"; do
        docker pull -q "$GHCR_PREFIX/$svc:$TAG" >/dev/null
        docker tag "$GHCR_PREFIX/$svc:$TAG" "$SIM_REGISTRY/$svc:$SIM_DRILL_TAG"
        docker push -q "$SIM_REGISTRY/$svc:$SIM_DRILL_TAG" >/dev/null
    done
fi

DEPLOY_ENV=(
    "DEPLOY_DIR=$SIM_DEPLOY_DIR"
    "VISWALL_REGISTRY=$SIM_REGISTRY"
    "COMPOSE_EXTRA_FILES=-f docker-compose.sim.yml"
    "HEALTH_TIMEOUT=300"
)
DEPLOY_TAG="$TAG"
if [ "$DRILL" = "--rollback-drill" ]; then
    # api-gateway gate passes (compose exec), public gate points at a closed
    # port -> deploy.sh must roll back to the last good tag and exit 1.
    DEPLOY_ENV+=("PUBLIC_HEALTH_URL=http://127.0.0.1:9/")
    DEPLOY_TAG="${SIM_DRILL_TAG:?drill tag is only available after the happy path}"
    EXPECTED_RC=1
else
    DEPLOY_ENV+=("PUBLIC_HEALTH_URL=$SIM_HEALTH_URL")
fi
DEPLOY_ENV+=("VISWALL_TAG=$DEPLOY_TAG")

# --- 3. prepare the target ----------------------------------------------------
log "preparing $SIM_TARGET:$SIM_DEPLOY_DIR"
sim_ssh "mkdir -p '$SIM_DEPLOY_DIR'"
if ! sim_ssh "git -C '$SIM_DEPLOY_DIR' rev-parse --is-inside-work-tree" >/dev/null 2>&1; then
    log "cloning $SIM_REPO onto the target"
    sim_ssh "git clone --depth 50 '$SIM_REPO' '$SIM_DEPLOY_DIR'"
else
    sim_ssh "git -C '$SIM_DEPLOY_DIR' fetch origin main --depth 50"
fi
# deploy.sh re-execs a copy of itself taken at invocation time, so the
# checkout must already match $SHA or the stale script silently drops
# newer deploy.sh features (seen: a pre-VISWALL_SKIP_PULL copy ignored
# COMPOSE_EXTRA_FILES and started the full production model).
sim_ssh "git -C '$SIM_DEPLOY_DIR' reset --hard '$SHA' 2>/dev/null || true"

log "writing sim .env on the target"
SIM_ENV_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -d '+/=')"
sim_ssh "cat > '$SIM_DEPLOY_DIR/deployments/docker/.env' <<ENVEOF
COMPOSE_PROJECT_NAME=viswall-sim
DOMAIN=titan-sim.internal
LETSENCRYPT_EMAIL=sim@example.com
DB_PASSWORD=$SIM_ENV_PASSWORD
JWT_SECRET_KEY=$SIM_ENV_PASSWORD
CORS_ORIGINS=http://127.0.0.1:8088
GRAFANA_PASSWORD=$SIM_ENV_PASSWORD
SOGO_DB_PASS=$SIM_ENV_PASSWORD
ADMIN_USERNAME=viswall-admin
ADMIN_PASSWORD=$SIM_ENV_PASSWORD
ENVEOF"
# The sim override gates the host-mutating agents — ship it explicitly so the
# harness works from any branch (the file may not be on main yet).
log "shipping docker-compose.sim.yml to the target"
timeout 30 scp -q "$(dirname "${BASH_SOURCE[0]}")/../deployments/docker/docker-compose.sim.yml" \
    "$SIM_TARGET:$SIM_DEPLOY_DIR/deployments/docker/docker-compose.sim.yml"

log "harbor login on the target (image pull)"
sim_ssh "printf '%s' '$HARBOR_PASS' | docker login '${SIM_REGISTRY%%/*}' --username '$HARBOR_USER' --password-stdin"

# Pre-pull sequentially on the target: `docker compose pull` fires parallel
# token requests that Harbor intermittently denies for the robot account
# (seen 3/3 on titan, never with plain docker pull).
DEPLOY_ENV+=("VISWALL_SKIP_PULL=1")
for svc in "${SERVICES[@]}"; do
    sim_ssh "docker pull '$SIM_REGISTRY/$svc:$DEPLOY_TAG'" >/dev/null
done
for svc in "${SERVICES[@]}"; do
    sim_ssh "docker pull '$SIM_REGISTRY/$svc:$SIM_DRILL_TAG'" >/dev/null
done


# --- 4. run the real deploy.sh on the target ----------------------------------

BEFORE_GOOD="$(sim_ssh "cat '$SIM_DEPLOY_DIR/deployments/docker/.last-good-tag' 2>/dev/null" || true)"
log "running deploy.sh on the target (tag $DEPLOY_TAG, drill: ${DRILL:-no}, last-good: ${BEFORE_GOOD:-<none>})"
REMOTE_ENV=""
for kv in "${DEPLOY_ENV[@]}"; do
    key="${kv%%=*}"
    val="${kv#*=}"
    REMOTE_ENV+="$(printf 'export %q=%q; ' "$key" "$val")"
done
set +e
sim_ssh "$REMOTE_ENV bash '$SIM_DEPLOY_DIR/scripts/deploy.sh' '$DEPLOY_TAG' '$SHA'"
DEPLOY_RC=$?
set -e

# --- 5. assertions -------------------------------------------------------------
if [ "$DRILL" = "--rollback-drill" ]; then
    if [ "$DEPLOY_RC" -ne 1 ]; then
        die "rollback drill expected deploy.sh exit 1, got $DEPLOY_RC"
    fi
    LAST_GOOD="$(sim_ssh "cat '$SIM_DEPLOY_DIR/deployments/docker/.last-good-tag'")"
    if [ -z "$BEFORE_GOOD" ] || [ "$LAST_GOOD" != "$BEFORE_GOOD" ]; then
        die "rollback drill: .last-good-tag changed from '${BEFORE_GOOD:-<none>}' to '$LAST_GOOD'"
    fi
    [ "$LAST_GOOD" != "$DEPLOY_TAG" ] || die "rollback drill: drill tag was recorded as last-good"
    log "rollback drill OK: deploy failed as designed, last-good stays at $LAST_GOOD"
else
    if [ "$DEPLOY_RC" -ne 0 ]; then
        die "happy-path deploy failed with exit $DEPLOY_RC"
    fi
    RECORDED="$(sim_ssh "cat '$SIM_DEPLOY_DIR/deployments/docker/.last-good-tag'")"
    [ "$RECORDED" = "$TAG" ] || die ".last-good-tag is $RECORDED, expected $TAG"
    log "happy path OK: deployed and recorded $TAG"
fi

log "DONE — simulation passed (tag $TAG, target $SIM_TARGET)"
