#!/usr/bin/env bash
# Self-check: the parameterized compose base must resolve to exactly the same
# effective configuration as the committed (HEAD) version when every
# parameterized variable is left unset — i.e. production behaviour is
# unchanged by the parameterization.
#
#   deployments/docker/docker-compose.yml   (working tree, parameterized)
#   git show HEAD:deployments/docker/docker-compose.yml
#
# Any difference between the two `docker compose config` renders is a
# regression and fails this script.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$repo_root"

base="deployments/docker/docker-compose.yml"
head_copy="deployments/docker/.compose-head-check.yml"

workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT

env_file="$workdir/empty.env"
: > "$env_file"

# Production supplies the `:?`-required variables via deployments/docker/.env;
# pin fixed stand-ins so `config` renders at all (identical for both sides).
# An explicit empty --env-file suppresses auto-loading of a real .env, and the
# -u flags force the parameterized variables to their production defaults.
env -u COMPOSE_PROJECT_NAME -u MAIL_DATA_VOLUME \
    -u VISWALL_V4_SUBNET -u IPV6_SUBNET \
    -u DNS_PUBLISH_ADDR -u DNS_PUBLISH_PORT \
    -u METRICS_INTERVAL -u METRICS_COLLECTOR_ENABLED -u METRICS_RETENTION_DAYS \
    DB_PASSWORD=selfcheck \
    JWT_SECRET_KEY=selfcheck \
    CORS_ORIGINS=https://selfcheck.invalid \
    DOMAIN=selfcheck.invalid \
    LETSENCRYPT_EMAIL=selfcheck@selfcheck.invalid \
    GRAFANA_PASSWORD=selfcheck \
  docker compose --env-file "$workdir/empty.env" \
    --project-directory deployments/docker -f "$base" config \
  > "$workdir/worktree.yml"

git show "HEAD:$base" > "$head_copy"

env -u COMPOSE_PROJECT_NAME -u MAIL_DATA_VOLUME \
    -u VISWALL_V4_SUBNET -u IPV6_SUBNET \
    -u DNS_PUBLISH_ADDR -u DNS_PUBLISH_PORT \
    -u METRICS_INTERVAL -u METRICS_COLLECTOR_ENABLED -u METRICS_RETENTION_DAYS \
    DB_PASSWORD=selfcheck \
    JWT_SECRET_KEY=selfcheck \
    CORS_ORIGINS=https://selfcheck.invalid \
    DOMAIN=selfcheck.invalid \
    LETSENCRYPT_EMAIL=selfcheck@selfcheck.invalid \
    GRAFANA_PASSWORD=selfcheck \
  docker compose --env-file "$workdir/empty.env" \
    --project-directory deployments/docker -f "$head_copy" config \
  > "$workdir/head.yml"

rm -f "$head_copy"

if diff -u "$workdir/head.yml" "$workdir/worktree.yml"; then
  echo "OK: parameterized base resolves byte-identically to HEAD with defaults unset"
else
  echo "FAIL: effective config differs from HEAD (diff above)" >&2
  exit 1
fi
