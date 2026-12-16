#!/bin/sh
# Render tells the service which port to listen on in $PORT (10000 by default).
set -e
export PORT="${PORT:-10000}"
mkdir -p /tmp/gw
if [ -z "$GW_ADMIN_KEY" ]; then
  echo "NOTE: GW_ADMIN_KEY is not set, so the admin portal is locked. Add it under Environment in Render."
fi
echo "Starting LLM gateway (lite) on port $PORT"
exec supervisord -c /app/deploy/render/supervisord.conf
