#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
exec python3 "$HERE/site.py" "${TEST_STANDS_PORTAL_TARGET:-portal}" "$@"
