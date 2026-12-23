#!/bin/sh
# Grail installer: checks Docker, writes .env, starts everything.
# Safe to run again (it keeps your .env and data).
#
# From a copy of the repository:   ./install.sh
# Without one (a new ./grail folder, the ready-made image):
#   curl -fsSL https://raw.githubusercontent.com/grail-studio/grail/main/install.sh | sh
set -e
UPSTREAM=grail-studio/grail

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install it first: https://docs.docker.com/engine/install/"
  echo "(on Raspberry Pi OS, Debian or Ubuntu: curl -fsSL https://get.docker.com | sh)"
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 is missing (the 'docker compose' command). See https://docs.docker.com/compose/install/"
  exit 1
fi

# Where to install: next to this script in a copy of the repository, here if
# this folder already holds an install, else a new ./grail folder with the two
# files it needs.
if [ -f "$0" ] && [ -f "$(dirname "$0")/docker-compose.yml" ]; then
  cd "$(dirname "$0")"
elif [ ! -f docker-compose.yml ]; then
  mkdir -p grail
  cd grail
  for f in docker-compose.yml .env.example; do
    [ -f "$f" ] || curl -fsSL "https://raw.githubusercontent.com/$UPSTREAM/main/$f" -o "$f"
  done
  echo "Installing Grail in $(pwd)"
elif [ ! -d .git ] && [ ! -f server/Dockerfile ]; then
  # An install from before: bring its docker-compose.yml up to date (the
  # old one is kept as docker-compose.yml.old). .env and data stay as they are.
  if curl -fsSL "https://raw.githubusercontent.com/$UPSTREAM/main/docker-compose.yml" -o docker-compose.yml.new; then
    if cmp -s docker-compose.yml docker-compose.yml.new; then
      rm -f docker-compose.yml.new
    else
      mv docker-compose.yml docker-compose.yml.old
      mv docker-compose.yml.new docker-compose.yml
      echo "Updated docker-compose.yml (the old one is docker-compose.yml.old)"
    fi
  fi
fi

# Asks on the terminal, also when this script itself comes through a pipe.
ask() {
  printf "%s" "$1"
  answer=""
  if [ -t 0 ]; then
    read -r answer || answer=""
  else
    { read -r answer </dev/tty; } 2>/dev/null || answer=""
  fi
}

if [ ! -f .env ]; then
  cp .env.example .env
  ask "Music folder [./music]: "
  music="$answer"
  if [ -n "$music" ]; then
    # escape for sed: \ & and the | delimiter
    esc=$(printf '%s' "$music" | sed 's/[\\&|]/\\&/g')
    sed -i.bak "s|^MUSIC_DIR=.*|MUSIC_DIR=$esc|" .env && rm -f .env.bak
  fi
fi

# The ready-made image: of the GitHub repo this was cloned from, else Grail's own.
if ! grep -q '^GRAIL_IMAGE=.' .env 2>/dev/null; then
  repo=$(git remote get-url origin 2>/dev/null | sed -n 's#.*github\.com[:/]\([^/]*/[^/.]*\)\(\.git\)*$#\1#p' | tr 'A-Z' 'a-z')
  [ -n "$repo" ] || repo="$UPSTREAM"
  if grep -q '^GRAIL_IMAGE=' .env; then
    sed -i.bak "s|^GRAIL_IMAGE=.*|GRAIL_IMAGE=ghcr.io/$repo:latest|" .env && rm -f .env.bak
  else
    printf '\nGRAIL_IMAGE=ghcr.io/%s:latest\n' "$repo" >> .env
  fi
fi

# The key Grail's updater listens to (Settings → Updates).
if ! grep -q '^GRAIL_UPDATE_TOKEN=.' .env 2>/dev/null; then
  token=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
  if grep -q '^GRAIL_UPDATE_TOKEN=' .env; then
    sed -i.bak "s|^GRAIL_UPDATE_TOKEN=.*|GRAIL_UPDATE_TOKEN=$token|" .env && rm -f .env.bak
  else
    printf '\nGRAIL_UPDATE_TOKEN=%s\n' "$token" >> .env
  fi
fi

# How much memory Grail may take: about 40% of this machine's, 1–4 GB.
if ! grep -q '^GRAIL_MEMORY=.' .env 2>/dev/null; then
  kb=$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null)
  [ -n "$kb" ] || kb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 4294967296) / 1024 ))
  mb=$(( kb / 1024 * 4 / 10 / 256 * 256 ))
  [ "$mb" -lt 1024 ] && mb=1024
  [ "$mb" -gt 4096 ] && mb=4096
  if grep -q '^GRAIL_MEMORY=' .env; then
    sed -i.bak "s|^GRAIL_MEMORY=.*|GRAIL_MEMORY=${mb}m|" .env && rm -f .env.bak
  else
    printf '\nGRAIL_MEMORY=%sm\n' "$mb" >> .env
  fi
fi

. ./.env
mkdir -p "${MUSIC_DIR:-./music}" "${DATA_DIR:-./data}" "${INBOX_DIR:-./inbox}"

# The ready-made image (a minute), else build here from the source.
if [ -n "$GRAIL_IMAGE" ] && docker compose pull grail slskd updater; then
  docker compose up -d
elif [ -f server/Dockerfile ]; then
  if [ -n "$GRAIL_IMAGE" ]; then
    echo "No ready-made image at $GRAIL_IMAGE: building it here (10–20 minutes on a Raspberry Pi)."
    # Forget it, so later commands (the speaker, updates) use the local build too.
    sed -i.bak "s|^GRAIL_IMAGE=.*|GRAIL_IMAGE=|" .env && rm -f .env.bak
  fi
  GRAIL_IMAGE=grail:latest docker compose up -d --build
else
  echo "Couldn't download $GRAIL_IMAGE. Check the internet connection and run this again,"
  echo "or clone https://github.com/$UPSTREAM to build Grail here."
  exit 1
fi

port="${GRAIL_PORT:-8080}"
host=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -n "$host" ] || host=localhost
echo
echo "Grail is starting. Open http://$host:$port and create the admin account."
echo "Logs:    cd $(pwd) && docker compose logs -f grail"
echo "Updates: Settings → Updates in Grail (or here: docker compose pull && docker compose up -d)"
