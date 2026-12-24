#!/bin/sh
set -eu

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  echo "Applying database migrations with Alembic..."
  alembic upgrade head
fi

exec "$@"
