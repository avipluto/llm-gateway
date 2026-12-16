#!/bin/sh
# Entry point of the Space container: works out the public URL, then starts every process.
set -e

# Hugging Face sets SPACE_HOST (e.g. avipluto-llm-gateway.hf.space). Locally we run on :7860.
export SPACE_HOST="${SPACE_HOST:-localhost:7860}"
case "$SPACE_HOST" in
  localhost*|127.*) export PUBLIC_URL="http://$SPACE_HOST" ;;
  *)                export PUBLIC_URL="https://$SPACE_HOST" ;;
esac

# Grafana is public and read-only (anonymous viewers). Its admin login gets a random
# password nobody knows, and the login form is turned off as well.
export GF_SECURITY_ADMIN_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"

mkdir -p /tmp/gw /tmp/grafana/data /tmp/grafana/logs /tmp/grafana/plugins /tmp/prometheus

if [ -z "$GW_ADMIN_KEY" ]; then
  echo "NOTE: GW_ADMIN_KEY secret is not set, so the admin portal is locked. Add it in the Space settings."
fi
echo "Starting LLM gateway stack at $PUBLIC_URL"
exec supervisord -c /app/deploy/hf-space/supervisord.conf
