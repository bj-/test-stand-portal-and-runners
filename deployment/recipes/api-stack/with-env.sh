#!/bin/sh
set -eu
# runtime.env must come only from credentials.mjs, whose grammar is shell-safe.
set -a
. "${RUNTIME_ENV:-/stand-secrets/runtime.env}"
set +a
mode=$1
shift
case "$mode" in
  postgres) exec /usr/local/bin/docker-entrypoint.sh postgres "$@" ;;
  valkey) exec /usr/local/bin/docker-entrypoint.sh valkey-server --requirepass "$REDIS_PASSWORD" --appendonly yes "$@" ;;
  *) echo 'Usage: with-env.sh postgres|valkey' >&2; exit 2 ;;
esac
