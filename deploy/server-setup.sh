#!/bin/bash
# One-time server setup for the bot (Ubuntu 22.04/24.04). Paste it as the
# "launch script" when creating an AWS Lightsail instance (or any cloud
# server's "user data"), or run it with sudo on a fresh server.
#
# It installs Docker, adds 2 GB of swap (IB Gateway + the bot fit in a 2 GB
# server with it), downloads the bot and builds it. It never asks for or
# stores your IB password: you type that into deploy/gateway.env yourself.
# When it's done, ~/SETUP_DONE exists (about 5-10 minutes): /home/ubuntu on
# AWS Lightsail / Ubuntu images, /root where you log in as root (Hetzner).
set -euo pipefail
if id ubuntu >/dev/null 2>&1; then
  OWNER=ubuntu
  USER_HOME=/home/ubuntu
else
  OWNER=root
  USER_HOME=/root
fi
REPO=https://github.com/gRaytan/Options-Analyzer.git

if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

command -v git >/dev/null || (apt-get update && apt-get install -y git)
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
[ "$OWNER" = root ] || usermod -aG docker "$OWNER"

cd "$USER_HOME"
[ -d Options-Analyzer ] || git clone "$REPO"
cd Options-Analyzer
[ -f deploy/gateway.env ] || cp deploy/gateway.env.example deploy/gateway.env
[ -f .env ] || cp .env.example .env
chmod 600 deploy/gateway.env .env
chown -R "$OWNER:$OWNER" "$USER_HOME/Options-Analyzer"

# Download IB Gateway and build the bot now, so starting it later is quick.
docker compose pull ib-gateway || true
docker compose build || true

touch "$USER_HOME/SETUP_DONE"
