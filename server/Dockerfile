FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libsndfile1 \
    libchromaprint-tools \
    mpv \
    alsa-utils \
    shairport-sync avahi-daemon dbus \
    bluez-alsa-utils libasound2-plugin-bluez \
    curl \
    unzip \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Deno JS runtime — yt-dlp (>=2025.11.12) needs it to fully resolve YouTube's
# stream signatures. Without it, metadata/search still work (no signature
# needed there), but the actual video-data download can 403 on formats that
# require signature decryption.
ENV DENO_INSTALL=/usr/local
RUN curl -fsSL https://deno.land/install.sh | sh -s -- -y \
    && deno --version

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN playwright install-deps chromium && playwright install chromium

COPY . .

# Data dirs are mounted as volumes; create defaults so the app starts cleanly
RUN mkdir -p /data /downloads /music

# The release this image is (Settings → Updates compares it with the newest);
# GitHub Actions passes the tag. Last, so it doesn't spoil the layer cache.
ARG GRAIL_VERSION=dev
ENV GRAIL_VERSION=$GRAIL_VERSION

# MALLOC_ARENA_MAX: fewer malloc pools for the server's many threads, 36 MB
# less kept after a run of heavy jobs (measured on a Pi 5).
ENV PYTHONPATH=/app \
    MUSIC_MANAGER_DATA=/data \
    MUSIC_DOWNLOAD_DIR=/downloads \
    MUSIC_LIBRARY_DIR=/music \
    MALLOC_ARENA_MAX=2

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD curl -sf http://localhost:8080/api/health || exit 1

CMD ["python", "web/app.py"]