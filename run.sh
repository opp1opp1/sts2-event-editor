#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -r requirements.txt; } || exit 1
# Exit code 3 means "updated, start the new version" (see app/updater.py).
export STS2_SUPERVISED=1
while true; do
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8765}"
  code=$?
  [ "$code" -eq 3 ] || exit "$code"
  echo "Restarting after update..."
done
