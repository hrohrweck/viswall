#!/usr/bin/env bash
# allow: SIZE_OK — one sequential run pipeline over shared run state
# (run dir, compose array, sourced env); every decision is already extracted
# to lib/run_config.py, lib/env_gen.py and reporting/junit_summary.py.
# Viswall E2E runner — the single entry point behind `make e2e`.
#
# One run = one isolated container-tier stack: generated per-run env (unique
# compose project, unique bridge subnets, throwaway credentials), pre-flight
# checks, an EXPLICIT service list booted from the composed stack, polled
# health gates, the selected capability tests, a run report under
# tests/e2e/runs/<run_id>/, and a teardown that leaves zero containers,
# networks and volumes behind.
#
# Every compose `up` in this file names its services explicitly — a bare
# `up` would start the privileged host-network agents; lib/test_runner_contract.py
# pins this. Contract for the E2E_* variables exported to pytest lives in
# tests/e2e/README.md.
#
# Environment:
#   CAPABILITIES        comma list, or "smoke" (default): boot the default
#                       container-tier stack and run `-m container`
#   E2E_TIER            container (default) | vm — vm boots the base platform
#                       only and runs the vm-marker enforcement tests
#                       (disposable QEMU/KVM VMs per test via vm/vm_factory.py)
#   E2E_PLAN=1|--plan   dry run: print the resolved config, start nothing
#   E2E_IMAGE_SOURCE    source (default, build from the working tree) | ghcr
#                       (pull api-gateway/web-ui from ghcr.io/hrohrweck/viswall)
#   E2E_IMAGE_TAG       ghcr tag (default: main; sha-<short7> also valid)
#   E2E_BOOT_TIMEOUT    health-gate deadline in seconds (default 240)
#   E2E_PORT_*          pin a host port (busy + pinned = named failure;
#                       busy + unpinned = per-run remap, printed)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"
E2E="$REPO_ROOT/tests/e2e"
PY="$E2E/.venv/bin/python"
RUNS_DIR="$E2E/runs"
COMPOSE_BASE="deployments/docker/docker-compose.yml"
COMPOSE_E2E="deployments/docker/docker-compose.e2e.yml"
CERTS_DIR_NAME="certs"

CAPABILITIES="${CAPABILITIES:-}"
E2E_TIER="${E2E_TIER:-container}"
E2E_IMAGE_SOURCE="${E2E_IMAGE_SOURCE:-source}"
E2E_IMAGE_TAG="${E2E_IMAGE_TAG:-main}"
E2E_BOOT_TIMEOUT="${E2E_BOOT_TIMEOUT:-240}"

PLAN=0
[ "${E2E_PLAN:-0}" = "1" ] && PLAN=1
if [ "${1:-}" = "--plan" ]; then PLAN=1; shift; fi
[ $# -eq 0 ] || { echo "usage: run_e2e.sh [--plan] (env: CAPABILITIES, E2E_TIER, E2E_PLAN, E2E_IMAGE_SOURCE, E2E_IMAGE_TAG, E2E_BOOT_TIMEOUT, E2E_PORT_*)" >&2; exit 2; }

log()  { printf '[e2e] %s\n' "$*"; }
die()  { printf '[e2e] FATAL: %s\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------------------
# 1. Capability selection (lib/run_config.py owns the decision, incl. E2E_TIER)
# --------------------------------------------------------------------------
SELECTION="$("$PY" "$E2E/lib/run_config.py" select --capabilities "$CAPABILITIES" --tier "$E2E_TIER")"
SERVICES_STR="$(sed -n 's/^SERVICES=//p'  <<<"$SELECTION")"
SELECTED_CAPS="$(sed -n 's/^SELECTED_CAPS=//p' <<<"$SELECTION")"
read -r -a PYTEST_ARGS <<<"$(sed -n 's/^PYTEST_ARGS=//p' <<<"$SELECTION")"
read -r -a SERVICES_ARR <<<"$SERVICES_STR"
has_service() { [[ " $SERVICES_STR " == *" $1 "* ]]; }
CAP_LABEL="${SELECTED_CAPS:-smoke (default)}"

# --------------------------------------------------------------------------
# 2. Per-run identity and env (lib/env_gen.py owns generation)
# --------------------------------------------------------------------------
RUN_ID="$("$PY" "$E2E/lib/env_gen.py" new-id)"
mkdir -p "$RUNS_DIR"
if [ "$PLAN" = "1" ]; then
  RUN_DIR="$(mktemp -d "$RUNS_DIR/.plan-XXXXXX")"
  trap 'rm -rf "$RUN_DIR"' EXIT
else
  RUN_DIR="$RUNS_DIR/$RUN_ID"
fi
mkdir -p "$RUN_DIR" "$RUN_DIR/logs" "$RUN_DIR/$CERTS_DIR_NAME"
ENV_FILE="$RUN_DIR/env"
OVERRIDE_FILE="$RUN_DIR/override.yml"
CERT_DIR="$RUN_DIR/$CERTS_DIR_NAME"

# Existing docker networks' subnets, so the per-run bridge subnets never
# overlap a network that is already on this host.
AVOID=""
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  for net in $(docker network ls --format '{{.Name}}'); do
    AVOID+="$(docker network inspect "$net" --format '{{range .IPAM.Config}}{{.Subnet}},{{end}}' 2>/dev/null || true)"
  done
fi
"$PY" "$E2E/lib/env_gen.py" write "$RUN_DIR" "$RUN_ID" --avoid "$AVOID"
set -a; . "$ENV_FILE"; set +a
log "run $RUN_ID — project $COMPOSE_PROJECT_NAME (v4 $VISWALL_V4_SUBNET, v6 $IPV6_SUBNET)"

# --------------------------------------------------------------------------
# 3. Host ports: default compose bindings, or per-run remaps when busy
#    (spec: service|E2E_PORT var|default host port|container port|bind ip|mechanism)
#    mechanism "override" = written into override.yml ports; "env" = published
#    via an env var the compose file interpolates (dns publish port).
# --------------------------------------------------------------------------
PORT_SPECS=(
  "postgres|E2E_PORT_POSTGRES|5432|5432|127.0.0.1|override"
  "redis|E2E_PORT_REDIS|6379|6379|127.0.0.1|override"
  "api-gateway|E2E_PORT_API|8010|8000|127.0.0.1|override"
  "web-ui|E2E_PORT_WEB|8088|80|127.0.0.1|override"
  "nginx|E2E_PORT_HTTP|80|80|0.0.0.0|override"
  "nginx|E2E_PORT_HTTPS|443|443|0.0.0.0|override"
  "sogo|E2E_PORT_SOGO|20000|20000|127.0.0.1|override"
  "prometheus|E2E_PORT_PROMETHEUS|9091|9090|127.0.0.1|override"
  "grafana|E2E_PORT_GRAFANA|3001|3000|127.0.0.1|override"
  "mail-service|E2E_PORT_SMTP|25|25|0.0.0.0|override"
  "mail-service|E2E_PORT_SUBMISSION|587|587|0.0.0.0|override"
  "mail-service|E2E_PORT_SMTPS|465|465|0.0.0.0|override"
  "mail-service|E2E_PORT_IMAP|143|143|0.0.0.0|override"
  "mail-service|E2E_PORT_IMAPS|993|993|0.0.0.0|override"
  "mail-service|E2E_PORT_POP3|110|110|0.0.0.0|override"
  "mail-service|E2E_PORT_POP3S|995|995|0.0.0.0|override"
  "dns-service|E2E_PORT_DNS|5353|53|127.0.0.1|env"
  "dns-service|E2E_PORT_DNS_API|8082|8082|127.0.0.1|override"
)
command -v ss >/dev/null 2>&1 || die "pre-flight: ss (iproute2) not found — cannot check host ports"
BUSY_PORTS=" $(ss -ltnH 2>/dev/null | awk '{print $4}' | sed 's/.*:\([0-9]\+\)$/\1/' | sort -un | tr '\n' ' ')$(ss -lnuH 2>/dev/null | awk '{print $4}' | sed 's/.*:\([0-9]\+\)$/\1/' | sort -un | tr '\n' ' ')"
port_busy() { [[ "$BUSY_PORTS" == *" $1 "* ]]; }
pick_free_port() {
  "$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

declare -A CHOSEN_PORT SVC_PORT_ENTRIES SVC_REMAPPED
for spec in "${PORT_SPECS[@]}"; do
  IFS='|' read -r svc var default cport ip mechanism <<<"$spec"
  has_service "$svc" || continue
  if [ -n "${!var:-}" ]; then
    port_busy "${!var}" && die "pre-flight: $var=${!var} (service $svc) is already in use on this host (ss)"
    CHOSEN_PORT[$var]="${!var}"
  elif port_busy "$default"; then
    CHOSEN_PORT[$var]="$(pick_free_port)"
    log "port $default busy ($svc) — remapping $var to ${CHOSEN_PORT[$var]} for this run"
    SVC_REMAPPED[$svc]=1
  else
    CHOSEN_PORT[$var]="$default"
  fi
  export "$var=${CHOSEN_PORT[$var]}"
  if [ "$mechanism" = "override" ]; then
    SVC_PORT_ENTRIES[$svc]+="$ip:${CHOSEN_PORT[$var]}:$cport;"
  else
    sed -i "s/^DNS_PUBLISH_PORT=.*/DNS_PUBLISH_PORT=${CHOSEN_PORT[$var]}/" "$ENV_FILE"
    export DNS_PUBLISH_PORT="${CHOSEN_PORT[$var]}"
  fi
done

# --------------------------------------------------------------------------
# 4. Per-run throwaway TLS cert (nginx termination + the mail-service
#    fullchain/privkey single-file bind mounts).
# --------------------------------------------------------------------------
if [ "$PLAN" = "0" ]; then
  command -v openssl >/dev/null 2>&1 || die "pre-flight: openssl not found — cannot generate the run cert"
  openssl req -x509 -nodes -newkey rsa:2048 -days 2 \
    -keyout "$CERT_DIR/nginx.key" -out "$CERT_DIR/nginx.crt" \
    -subj "/CN=$DOMAIN" \
    -addext "subjectAltName=DNS:$DOMAIN,DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
  cp "$CERT_DIR/nginx.crt" "$CERT_DIR/fullchain.pem"
  cp "$CERT_DIR/nginx.key" "$CERT_DIR/privkey.pem"
fi

# --------------------------------------------------------------------------
# 5. Generated per-run compose override: nginx TLS mounts (the entrypoint
#    uses an existing /etc/nginx/ssl cert instead of self-generating), nginx
#    without its sogo dependency (this stack never boots sogo), remapped
#    ports, and ghcr image overrides for api-gateway/web-ui.
# --------------------------------------------------------------------------
# One block per service (duplicate YAML keys make compose reject the file),
# assembled from: nginx TLS wiring, remapped ports, ghcr image overrides.
declare -A SVC_BLOCK
svc_section() {
  local svc="$1" line="$2"
  [ -z "${SVC_BLOCK[$svc]:-}" ] && SVC_BLOCK[$svc]="  $svc:"$'\n'
  SVC_BLOCK[$svc]+="$line"$'\n'
}
svc_section nginx "    depends_on: !override"
svc_section nginx "      - api-gateway"
svc_section nginx "      - web-ui"
# The baked nginx.conf.template declares `upstream sogo`, which only resolves
# when a sogo container is connected — this stack never boots one, so park
# the name on loopback (nginx -t passes; /sogo would 502).
svc_section nginx "    extra_hosts:"
svc_section nginx "      - \"sogo:127.0.0.1\""
svc_section nginx "    volumes:"
svc_section nginx "      - $CERT_DIR/nginx.crt:/etc/nginx/ssl/nginx.crt:ro"
svc_section nginx "      - $CERT_DIR/nginx.key:/etc/nginx/ssl/nginx.key:ro"
if [ "${SVC_REMAPPED[nginx]:-}" = "1" ]; then
  svc_section nginx "    ports: !override"
  IFS=';' read -r -a entries <<<"${SVC_PORT_ENTRIES[nginx]}"
  for entry in "${entries[@]}"; do
    [ -n "$entry" ] && svc_section nginx "      - \"$entry\""
  done
fi
for svc in $(printf '%s\n' "${!SVC_REMAPPED[@]}" | sort | grep -v '^nginx$' || true); do
  svc_section "$svc" "    ports: !override"
  IFS=';' read -r -a entries <<<"${SVC_PORT_ENTRIES[$svc]}"
  for entry in "${entries[@]}"; do
    [ -n "$entry" ] && svc_section "$svc" "      - \"$entry\""
  done
done
if [ "$E2E_IMAGE_SOURCE" = "ghcr" ]; then
  svc_section api-gateway "    image: ghcr.io/hrohrweck/viswall/api-gateway:$E2E_IMAGE_TAG"
  svc_section web-ui "    image: ghcr.io/hrohrweck/viswall/web-ui:$E2E_IMAGE_TAG"
fi
{
  echo "# Generated by run_e2e.sh for run $RUN_ID — not committed."
  echo "services:"
  for svc in nginx $(printf '%s\n' "${!SVC_BLOCK[@]}" | sort | grep -v '^nginx$' || true); do
    [ -n "${SVC_BLOCK[$svc]:-}" ] && printf '%s' "${SVC_BLOCK[$svc]}"
  done
} > "$OVERRIDE_FILE"

# Profiles are enabled on every invocation (up needs none of them because
# services are always named explicitly, but down/config/exec only see
# profiled services — nginx ("disabled"), mail-service ("mail") — when
# their profile is active; otherwise teardown would strand them).
COMPOSE=(docker compose -p "$COMPOSE_PROJECT_NAME"
  --project-directory "$REPO_ROOT/deployments/docker"
  --env-file "$ENV_FILE"
  --profile disabled --profile mail
  -f "$COMPOSE_BASE" -f "$COMPOSE_E2E" -f "$OVERRIDE_FILE")
COMPOSE_UP_CMD="docker compose -p $COMPOSE_PROJECT_NAME --project-directory $REPO_ROOT/deployments/docker --env-file $ENV_FILE --profile disabled --profile mail -f $COMPOSE_BASE -f $COMPOSE_E2E -f $OVERRIDE_FILE up -d --build ${SERVICES_ARR[*]}"

# --------------------------------------------------------------------------
# 6. Plan mode: print the fully resolved config and stop.
# --------------------------------------------------------------------------
if [ "$PLAN" = "1" ]; then
  cat <<EOF
=== E2E plan (dry run — nothing is started) ===
run id:            $RUN_ID
run dir:           $RUN_DIR
capabilities:      $CAP_LABEL
image source:      $E2E_IMAGE_SOURCE$( [ "$E2E_IMAGE_SOURCE" = "ghcr" ] && printf ' (tag %s)' "$E2E_IMAGE_TAG" )
compose project:   $COMPOSE_PROJECT_NAME
subnets:
  VISWALL_V4_SUBNET=$VISWALL_V4_SUBNET
  IPV6_SUBNET=$IPV6_SUBNET
env file ($ENV_FILE):
EOF
  sed 's/^/  /' "$ENV_FILE"
  echo "host ports:"
  for spec in "${PORT_SPECS[@]}"; do
    IFS='|' read -r svc var default cport _ip _mech <<<"$spec"
    has_service "$svc" || continue
    printf '  %-14s %s=%s (container %s)\n' "$svc" "$var" "${CHOSEN_PORT[$var]:-$default}" "$cport"
  done
  echo "services (explicit): ${SERVICES_STR:-(none — docs-only run, no stack)}"
  echo "compose up:"
  echo "  $COMPOSE_UP_CMD"
  [ "$E2E_IMAGE_SOURCE" = "ghcr" ] && echo "  docker compose -p $COMPOSE_PROJECT_NAME ... pull api-gateway web-ui && build fake-ollama nginx first"
  echo "override ($OVERRIDE_FILE):"
  sed 's/^/  /' "$OVERRIDE_FILE"
  echo "pytest:"
  echo "  $PY -m pytest tests/e2e ${PYTEST_ARGS[*]} -q --junitxml $RUN_DIR/junit.xml"
  echo "teardown:"
  echo "  docker compose -p $COMPOSE_PROJECT_NAME ... down -v --remove-orphans --rmi local; volume rm \$MAIL_DATA_VOLUME"
  echo "=== end plan ==="
  exit 0
fi

# From here on everything is recorded and torn down.
exec > >(tee -a "$RUN_DIR/console.log") 2>&1
trap 'exit 130' INT
trap 'exit 143' TERM
MAIL_CREATED=0
GIT_COMMIT="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
cleanup() {
  local rc=$?
  trap - EXIT INT TERM
  set +e
  echo "[e2e] teardown: compose down -v --remove-orphans --rmi local"
  docker compose -p "$COMPOSE_PROJECT_NAME" \
    --project-directory "$REPO_ROOT/deployments/docker" \
    --env-file "$ENV_FILE" \
    --profile disabled --profile mail \
    -f "$COMPOSE_BASE" -f "$COMPOSE_E2E" -f "$OVERRIDE_FILE" \
    down -v --remove-orphans --rmi local >>"$RUN_DIR/logs/teardown.log" 2>&1
  if [ "$MAIL_CREATED" = "1" ]; then
    docker volume rm "$MAIL_DATA_VOLUME" >/dev/null 2>&1 \
      || echo "[e2e] WARN: could not remove external volume $MAIL_DATA_VOLUME" >&2
  fi
  rm -f "$CERT_DIR"/nginx.crt "$CERT_DIR"/nginx.key "$CERT_DIR"/fullchain.pem "$CERT_DIR"/privkey.pem
  # Leftover audit — a run must leave zero containers/networks/volumes.
  local dirty=0
  for query in \
    "docker ps -aq --filter label=com.docker.compose.project=$COMPOSE_PROJECT_NAME|containers" \
    "docker network ls -q --filter label=com.docker.compose.project=$COMPOSE_PROJECT_NAME|networks" \
    "docker volume ls -q --filter label=com.docker.compose.project=$COMPOSE_PROJECT_NAME|volumes"; do
    local cmd="${query%|*}" kind="${query#*|}" found
    found="$(eval "$cmd" 2>/dev/null)"
    if [ -n "$found" ]; then
      echo "[e2e] DIRTY: leftover $kind for project $COMPOSE_PROJECT_NAME: $found" >&2
      dirty=1
    fi
  done
  docker volume inspect "$MAIL_DATA_VOLUME" >/dev/null 2>&1 \
    && { echo "[e2e] DIRTY: leftover external volume $MAIL_DATA_VOLUME" >&2; dirty=1; }
  if [ "$dirty" = "1" ] && [ "$rc" -eq 0 ]; then rc=1; fi
  exit "$rc"
}
trap cleanup EXIT

# --------------------------------------------------------------------------
# 7. Pre-flight (docker, mail external volume, bind sources)
# --------------------------------------------------------------------------
docker info >/dev/null 2>&1 || die "pre-flight: docker daemon unreachable"
docker compose version >/dev/null 2>&1 || die "pre-flight: docker compose v2 not available"
if has_service prometheus && [ ! -f deployments/docker/prometheus/prometheus.yml ]; then
  die "pre-flight: deployments/docker/prometheus/prometheus.yml (prometheus bind source) missing"
fi
if has_service mail-service; then
  docker volume create "$MAIL_DATA_VOLUME" >/dev/null
  MAIL_CREATED=1
  log "created external mail volume $MAIL_DATA_VOLUME"
fi

# --------------------------------------------------------------------------
# 8. Boot the explicit service list
# --------------------------------------------------------------------------
START_SECS=$SECONDS
if [ "$E2E_IMAGE_SOURCE" = "ghcr" ]; then
  log "pulling ghcr images (tag $E2E_IMAGE_TAG)"
  "${COMPOSE[@]}" pull api-gateway web-ui \
    || die "ghcr pull failed — ghcr.io/hrohrweck/viswall may need a docker login"
  for svc in fake-ollama nginx; do
    has_service "$svc" && "${COMPOSE[@]}" build "$svc"
  done
  log "starting services: ${SERVICES_ARR[*]}"
  "${COMPOSE[@]}" up -d "${SERVICES_ARR[@]}"
else
  log "building + starting services (source): ${SERVICES_ARR[*]}"
  "${COMPOSE[@]}" up -d --build "${SERVICES_ARR[@]}"
fi

# --------------------------------------------------------------------------
# 9. Health gates — bounded polling, no fixed sleeps
# --------------------------------------------------------------------------
BOOT_DEADLINE=$(( $(date +%s) + E2E_BOOT_TIMEOUT ))
wait_healthy() {
  local label="$1"; shift
  while true; do
    if "$@" >/dev/null 2>&1; then log "gate $label: healthy"; return 0; fi
    if [ "$(date +%s)" -ge "$BOOT_DEADLINE" ]; then
      echo "[e2e] FATAL: health gate '$label' not healthy within ${E2E_BOOT_TIMEOUT}s" >&2
      for svc in "${SERVICES_ARR[@]}"; do
        "${COMPOSE[@]}" logs --tail 200 "$svc" >"$RUN_DIR/logs/$svc.log" 2>/dev/null || true
      done
      exit 1
    fi
    sleep 2
  done
}
gate_postgres()    { "${COMPOSE[@]}" exec -T postgres pg_isready -U viswall 2>/dev/null | grep -q 'accepting connections'; }
gate_redis()       { "${COMPOSE[@]}" exec -T redis redis-cli ping 2>/dev/null | grep -q PONG; }
gate_fake_ollama() { "${COMPOSE[@]}" exec -T fake-ollama python3 -c 'import urllib.request as u; u.urlopen("http://localhost:11434/health", timeout=2)' 2>/dev/null; }
gate_api()         { curl -fsS --max-time 5 "http://127.0.0.1:${E2E_PORT_API}/health" 2>/dev/null | grep -q 'healthy'; }
gate_web()         { curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:${E2E_PORT_WEB}/" 2>/dev/null; }
gate_nginx()       { curl -kfsS -o /dev/null --max-time 5 "https://127.0.0.1:${E2E_PORT_HTTPS}/health" 2>/dev/null; }
gate_prometheus()  { curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:${E2E_PORT_PROMETHEUS}/-/ready" 2>/dev/null; }
gate_grafana()     { curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:${E2E_PORT_GRAFANA}/api/health" 2>/dev/null; }
gate_running()     { [ "$("${COMPOSE[@]}" ps --format '{{.State}}' "$1" 2>/dev/null)" = "running" ]; }

has_service postgres    && wait_healthy postgres gate_postgres
has_service redis       && wait_healthy redis gate_redis
has_service fake-ollama && wait_healthy fake-ollama gate_fake_ollama
has_service api-gateway && wait_healthy api-gateway gate_api
has_service web-ui      && wait_healthy web-ui gate_web
has_service nginx       && wait_healthy nginx gate_nginx
has_service prometheus  && wait_healthy prometheus gate_prometheus
has_service grafana     && wait_healthy grafana gate_grafana
has_service mail-service && wait_healthy mail-service "gate_running" mail-service
has_service dns-service  && wait_healthy dns-service "gate_running" dns-service
has_service sogo         && wait_healthy sogo "gate_running" sogo
BOOT_SECS=$(( SECONDS - START_SECS ))
log "stack healthy after ${BOOT_SECS}s"

# --------------------------------------------------------------------------
# 10. Run the selected tests with the E2E_* contract exported
# --------------------------------------------------------------------------
export E2E_RUN_DIR="$RUN_DIR" E2E_STACK_ID="$COMPOSE_PROJECT_NAME" E2E_COMMIT="$GIT_COMMIT"
export E2E_TIER="$E2E_TIER"
export E2E_DOMAIN="$DOMAIN" E2E_IMAGE_SOURCE="$E2E_IMAGE_SOURCE"
export E2E_ADMIN_USERNAME="$ADMIN_USERNAME" E2E_ADMIN_PASSWORD="$ADMIN_PASSWORD" E2E_ADMIN_EMAIL="$ADMIN_EMAIL"
if [ "${#SERVICES_ARR[@]}" -gt 0 ]; then
  # Base services back every non-docs run, so these ports always exist;
  # WEB/HTTPS ports exist only when web-ui/nginx boot (capability runs
  # select service subsets - auth boots neither).
  export E2E_BASE_URL="http://127.0.0.1:${E2E_PORT_API}"
  export E2E_API_URL="http://127.0.0.1:${E2E_PORT_API}/api/v1"
  export E2E_DB_URL="postgresql+asyncpg://viswall:${DB_PASSWORD}@127.0.0.1:${E2E_PORT_POSTGRES}/viswall"
  export E2E_REDIS_URL="redis://127.0.0.1:${E2E_PORT_REDIS}/0"
fi
[ -n "${E2E_PORT_WEB:-}" ] && export E2E_WEB_URL="http://127.0.0.1:${E2E_PORT_WEB}"
[ -n "${E2E_PORT_HTTPS:-}" ] && export E2E_HTTPS_URL="https://127.0.0.1:${E2E_PORT_HTTPS}"

TEST_START=$SECONDS
log "pytest: ${PYTEST_ARGS[*]}"
set +e
# -s: test evidence prints (observed before/after numbers) stream into
# console.log instead of dying in pytest's capture on green runs
"$PY" -m pytest tests/e2e "${PYTEST_ARGS[@]}" -q -s --junitxml "$RUN_DIR/junit.xml"
PYTEST_RC=$?
set -e
TEST_SECS=$(( SECONDS - TEST_START ))

# --------------------------------------------------------------------------
# 11. Run report (reporting/junit_summary.py + reporting/run_report.py)
# --------------------------------------------------------------------------
HEADER="$(printf 'stack: %s @ %s (image source: %s)\ncapabilities: %s\npytest selection: %s\nboot: %ss, tests: %ss' \
  "$COMPOSE_PROJECT_NAME" "$GIT_COMMIT" "$E2E_IMAGE_SOURCE" "$CAP_LABEL" "${PYTEST_ARGS[*]}" "$BOOT_SECS" "$TEST_SECS")"
"$PY" "$E2E/reporting/junit_summary.py" "$RUN_DIR" "$RUN_DIR/junit.xml" "$HEADER"

if [ "$PYTEST_RC" -ne 0 ]; then
  for svc in "${SERVICES_ARR[@]}"; do
    "${COMPOSE[@]}" logs --tail 200 "$svc" >"$RUN_DIR/logs/$svc.log" 2>/dev/null || true
  done
fi
log "run $RUN_ID done — report in $RUN_DIR/report.md; pytest exit $PYTEST_RC"
exit "$PYTEST_RC"
