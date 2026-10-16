#!/bin/sh
# Container entry point. Candles and the paper account live on a persistent volume
# (Railway sets RAILWAY_VOLUME_MOUNT_PATH); data/ and state/ point there.
set -eu
VAR_DIR="${RAILWAY_VOLUME_MOUNT_PATH:-/app/var}"
mkdir -p "$VAR_DIR/data" "$VAR_DIR/state"
ln -sfn "$VAR_DIR/data" /app/data
ln -sfn "$VAR_DIR/state" /app/state
exec /app/.venv/bin/quant-trading dashboard --host 0.0.0.0
