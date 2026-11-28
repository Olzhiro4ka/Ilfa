#!/bin/sh
set -eu
case "${1:-}" in
  api) exec uvicorn telemetry:api --host 0.0.0.0 --port 8000 --no-access-log ;;
  worker) exec python -m app.analytics worker ;;
  migrate) exec alembic upgrade head ;;
  staff-init) shift; exec python -m app.core.staff "$@" ;;
  bucket) exec python -c 'from telemetry import create_bucket; create_bucket()' ;;
  wait) exec python -c "from telemetry import wait_for_dependencies; wait_for_dependencies()" ;;
  metrics) exec uvicorn telemetry:exporter --host 0.0.0.0 --port 8000 --no-access-log ;;
  train-visits) shift; exec python -m app.clinical_ml.train "$@" ;;
  refresh) shift; exec python -m app.analytics refresh "$@" ;;
  *) echo "Unknown Ilfa command" >&2; exit 64 ;;
esac
