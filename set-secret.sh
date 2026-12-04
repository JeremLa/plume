#!/bin/sh
# Usage (value read from stdin): read -rsp 'Token: ' T; echo; printf %s "$T" | ssh nas /volume1/docker/journee-aventure/set-secret.sh HA_TOKEN; unset T
set -eu
cd "$(dirname "$0")"
KEY="$1"; VALUE="$(cat)"
touch .env; chmod 600 .env
grep -v "^$KEY=" .env > .env.tmp || true
printf '%s=%s\n' "$KEY" "$VALUE" >> .env.tmp
mv .env.tmp .env; chmod 600 .env
/usr/local/bin/docker compose up -d --force-recreate 2>&1 | tail -2
