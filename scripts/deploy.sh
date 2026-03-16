#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if docker compose version > /dev/null 2>&1; then
    COMPOSE="docker compose"
elif command -v docker-compose > /dev/null 2>&1; then
    COMPOSE="docker-compose"
else
    echo "==> Docker Compose not found, installing plugin..."
    DOCKER_CLI_PLUGINS="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
    mkdir -p "$DOCKER_CLI_PLUGINS"
    ARCH=$(uname -m)
    case "$ARCH" in
        x86_64)  ARCH="x86_64" ;;
        aarch64) ARCH="aarch64" ;;
        *) echo "ERROR: Unsupported architecture: $ARCH"; exit 1 ;;
    esac
    curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${ARCH}" \
        -o "$DOCKER_CLI_PLUGINS/docker-compose"
    chmod +x "$DOCKER_CLI_PLUGINS/docker-compose"
    if docker compose version > /dev/null 2>&1; then
        COMPOSE="docker compose"
    else
        echo "ERROR: Failed to install Docker Compose plugin."
        exit 1
    fi
fi
echo "    Using: $COMPOSE"

echo "==> Checking .env file..."
if [ ! -f .env ]; then
    echo "ERROR: .env file not found. Copy .env.example and fill in the values."
    exit 1
fi

echo "==> Pulling base images..."
$COMPOSE pull redis

echo "==> Building application images..."
$COMPOSE build

echo "==> Stopping running containers (if any)..."
$COMPOSE down --timeout 30

echo "==> Starting services..."
$COMPOSE up -d

echo "==> Waiting for API health check..."
for i in $(seq 1 30); do
    if curl -sf http://localhost:8099/health > /dev/null 2>&1; then
        echo "    API is healthy."
        break
    fi
    if [ "$i" -eq 30 ]; then
        echo "    WARNING: API health check not passing after 30s, check logs below."
    fi
    sleep 1
done

echo ""
echo "==> Container status:"
$COMPOSE ps
echo ""

echo "==> Cleaning up old images..."
docker image prune -f

echo ""
echo "==> Deploy complete. Tailing logs (Ctrl+C to stop)..."
echo ""
$COMPOSE logs -f --tail 10
