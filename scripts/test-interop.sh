#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec python3 -B scripts/validate_host_source.py --suite both \
  --host-source "${1:?Host checkout}" --host-sha "${2:?Host commit}" \
  --plugin-source "$PWD" --plugin-sha "$(git rev-parse HEAD)" \
  --output "${3:?Evidence directory}" --timeout 1200
