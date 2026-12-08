#!/usr/bin/env sh
set -eu

PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
    PYTHON="$PROJECT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON=$(command -v python3)
else
    PYTHON=$(command -v python)
fi

cd "$PROJECT_DIR"
exec "$PYTHON" "$PROJECT_DIR/src/sdp_sync.py" "$@"
