#!/bin/sh
# Grail installer: checks Docker, writes .env, starts everything.
# Safe to run again (it keeps your .env and data).
set -e
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install it first: https://docs.docker.com/engine/install/"
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 is missing (the 'docker compose' command). See https://docs.docker.com/compose/install/"
  exit 1
fi

if [ ! -f .env ]; then
  cp .env.example .env
  printf "Music folder [./music]: "
  read -r music || music=""
  if [ -n "$music" ]; then
    # escape for sed: \ & and the | delimiter
    esc=$(printf '%s' "$music" | sed 's/[\\&|]/\\&/g')
    sed -i.bak "s|^MUSIC_DIR=.*|MUSIC_DIR=$esc|" .env && rm -f .env.bak
  fi
fi

# The ready-made image of the GitHub repo this was cloned from, if it has one.
if ! grep -q '^GRAIL_IMAGE=.' .env 2>/dev/null; then
  repo=$(git remote get-url origin 2>/dev/null | sed -n 's#.*github\.com[:/]\([^/]*/[^/.]*\)\(\.git\)*$#\1#p' | tr 'A-Z' 'a-z')
  if [ -n "$repo" ]; then
    if grep -q '^GRAIL_IMAGE=' .env; then
      sed -i.bak "s|^GRAIL_IMAGE=.*|GRAIL_IMAGE=ghcr.io/$repo:latest|" .env && rm -f .env.bak
    else
      printf '\nGRAIL_IMAGE=ghcr.io/%s:latest\n' "$repo" >> .env
    fi
  fi
fi

. ./.env
mkdir -p "${MUSIC_DIR:-./music}" "${DATA_DIR:-./data}"

# A ready-made image when there is one (a minute), else build here.
if [ -n "$GRAIL_IMAGE" ] && docker compose pull grail; then
  docker compose up -d
else
  if [ -n "$GRAIL_IMAGE" ]; then
    echo "No ready-made image at $GRAIL_IMAGE: building it here (10–20 minutes on a Raspberry Pi)."
    # Forget it, so later commands (the speaker, updates) use the local build too.
    sed -i.bak "s|^GRAIL_IMAGE=.*|GRAIL_IMAGE=|" .env && rm -f .env.bak
  fi
  GRAIL_IMAGE=grail:latest docker compose up -d --build
fi

port="${GRAIL_PORT:-8080}"
host=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -n "$host" ] || host=localhost
echo
echo "Grail is starting. Open http://$host:$port and create the admin account."
echo "Logs: docker compose logs -f grail"
