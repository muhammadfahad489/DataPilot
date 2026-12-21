#!/bin/sh
# Start the API. On the first run, create the sample data and demo users.
set -e
DATA_DIR="${DATAPILOT_DATA_DIR:-/app/data}"
if [ ! -f "$DATA_DIR/shop.db" ]; then
  if [ -z "$DATAPILOT_DEMO_PASSWORD" ]; then
    echo "First run: set DATAPILOT_DEMO_PASSWORD (min 8 characters) to create demo users." >&2
    exit 1
  fi
  python -m datapilot seed --demo-password "$DATAPILOT_DEMO_PASSWORD"
fi
exec uvicorn datapilot.api:app --host 0.0.0.0 --port 8000
