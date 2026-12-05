#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
[[ -x .venv/bin/python ]] || { echo "Run ./scripts/setup.sh first." >&2; exit 1; }
export PLAYWRIGHT_BROWSERS_PATH="$PWD/.venv/browsers"
case "${1:-}" in
  "") selection='not live' ;;
  --live) export RUN_LIVE=1; selection='' ;;
  *) echo "Usage: $0 [--live]" >&2; exit 2 ;;
esac
exec .venv/bin/python -m pytest -m "$selection" -ra "${@:2}"
