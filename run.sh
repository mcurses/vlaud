#!/usr/bin/env bash
# One-shot transcribe: ./run.sh path/to/audio.m4a [--out meeting.md]
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -f .env ]]; then echo "Missing .env (copy from .env.example and fill in)" >&2; exit 1; fi
set -a; source .env; set +a
exec ./.venv/bin/python transcribe.py "$@"
