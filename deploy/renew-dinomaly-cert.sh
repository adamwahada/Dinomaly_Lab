#!/usr/bin/env bash
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$DEPLOY_DIR/.." && pwd)"
# Server-local settings live outside the repository.
ENV_FILE="${DINOMALY_ENV_FILE:-/etc/dinomaly/dashboard.docker.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi
TLS_DIR="${DINOMALY_TLS_HOST_PATH:?set DINOMALY_TLS_HOST_PATH in $ENV_FILE}"
RUN_UID="${DINOMALY_UID:-1000}"
RUN_GID="${DINOMALY_GID:-1000}"
RENEWED_MARKER="$TLS_DIR/work/dashboard-cert-renewed"

cd "$APP_DIR"
rm -f "$RENEWED_MARKER"

docker run --rm \
  --user "${RUN_UID}:${RUN_GID}" \
  -p 0.0.0.0:80:8080 \
  -v "$TLS_DIR/letsencrypt:/etc/letsencrypt" \
  -v "$TLS_DIR/work:/var/lib/letsencrypt" \
  -v "$TLS_DIR/logs:/var/log/letsencrypt" \
  certbot/certbot:v5.8.0 renew \
    --non-interactive \
    --http-01-port 8080 \
    --preferred-profile shortlived \
    --deploy-hook 'touch /var/lib/letsencrypt/dashboard-cert-renewed'

if [[ -f "$RENEWED_MARKER" ]]; then
  rm -f "$RENEWED_MARKER"
  docker compose \
    --env-file "$ENV_FILE" \
    -f deploy/compose.yaml \
    restart proxy
fi
