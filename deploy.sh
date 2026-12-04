#!/bin/bash
# Copy the app to the NAS and rebuild the container. Never touches .env or data/ (the story lives in data/).
set -euo pipefail
cd "$(dirname "$0")"
DEST=/volume1/docker/journee-aventure
tar czf - --exclude=__pycache__ Dockerfile compose.yaml .dockerignore requirements.txt .env.example README.md pytest.ini set-secret.sh app tests \
  | ssh nas "mkdir -p $DEST/data && cd $DEST && tar xzf - && { test -f .env || cp .env.example .env; } && chmod 600 .env && /usr/local/bin/docker compose up -d --build 2>&1 | tail -5"
