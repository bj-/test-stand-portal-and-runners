#!/usr/bin/env bash
# Linux host installation; no application deployment or package installation.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
exec python3 "$HERE/install.py" "$@"
