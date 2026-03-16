#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

DOCKER_CLI_PLUGINS="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
MACHINE=$(uname -m)
case "$MACHINE" in
    x86_64)  COMPOSE_ARCH="x86_64"; BUILDX_ARCH="amd64" ;;
    aarch64) COMPOSE_ARCH="aarch64"; BUILDX_ARCH="arm64" ;;
    *) echo "ERROR: Unsupported architecture: $MACHINE"; exit 1 ;;
esac

# Ensure buildx >= 0.17.0 is available (required by compose v2)
BUILDX_VERSION="0.21.1"
install_buildx() {
    echo "==> Installing Docker Buildx v${BUILDX_VERSION}..."
    mkdir -p "$DOCKER_CLI_PLUGINS"
    curl -fsSL "https://github.com/docker/buildx/releases/download/v${BUILDX_VERSION}/buildx-v${BUILDX_VERSION}.linux-${BUILDX_ARCH}" \
        -o "$DOCKER_CLI_PLUGINS/docker-buildx"
    chmod +x "$DOCKER_CLI_PLUGINS/docker-buildx"
}

if ! docker buildx version > /dev/null 2>&1; then
    install_buildx
else
    BUILDX_VER=$(docker buildx version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)
    BUILDX_MINOR=$(echo "$BUILDX_VER" | cut -d. -f2)
    if [ "${BUILDX_MINOR:-0}" -lt 17 ]; then
        install_buildx
    fi
fi

# Ensure docker compose is available
if docker compose version > /dev/null 2>&1; then
    COMPOSE="docker compose"
elif command -v docker-compose > /dev/null 2>&1; then
    COMPOSE="docker-compose"
else
    echo "==> Docker Compose not found, installing plugin..."
    mkdir -p "$DOCKER_CLI_PLUGINS"
    curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${COMPOSE_ARCH}" \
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
