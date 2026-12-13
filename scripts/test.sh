#!/bin/sh
# QA gate: real PostgreSQL 16 (TCP + SCRAM) when the PoC uses a DB, plus ruff + mypy + pytest.
# Use your own PostgreSQL instead of the bundled local cluster:
#   DATABASE_URL=postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55432/qa_2593 SKIP_PG_START=1 sh scripts/test.sh
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
export PG_DB=${PG_DB:-qa_2593}
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55640/qa_2593}
if [ "${SKIP_PG_START:-0}" != "1" ] && [ -x scripts/pg_start.sh ]; then
  sh scripts/pg_start.sh
  trap 'sh scripts/pg_stop.sh >/dev/null 2>&1 || true' EXIT INT TERM
fi
"$PY" scripts/reset_db.py
"$PY" -m alembic upgrade head
"$PY" -m alembic check
"$PY" -m ruff check --force-exclude app tests
"$PY" -m mypy app tests
"$PY" -m pytest "$@"
