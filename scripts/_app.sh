#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
[[ -x .venv/bin/python ]] || { echo "Run ./scripts/setup.sh first." >&2; exit 1; }
exec .venv/bin/python -m branch_agent.lifecycle "$@"
