#!/bin/sh

set -eu

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
VERSION_FILE="$ROOT_DIR/VERSION"

if [ ! -f "$VERSION_FILE" ]; then
    echo "VERSION file not found: $VERSION_FILE" >&2
    exit 1
fi

cd "$ROOT_DIR"

version="$(tr -d '\r\n' < "$VERSION_FILE")"

if [ -z "$version" ]; then
    echo "VERSION file is empty" >&2
    exit 1
fi

POH_BUILD_COMMIT="$(git rev-parse --short=7 HEAD 2>/dev/null || true)"
POH_BUILD_TIME="$(date -u '+%Y-%m-%d %H:%M:%S UTC')"
export POH_BUILD_COMMIT POH_BUILD_TIME

echo "Building app version ${version}${POH_BUILD_COMMIT:+-${POH_BUILD_COMMIT}} at ${POH_BUILD_TIME}"

exec docker compose up --build -d app
