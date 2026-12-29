#!/usr/bin/env bash
# Reference solution: install the optimised settlement engine and rebuild.
set -euo pipefail
SOLUTION_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${SETTLEMENT_APP_DIR:-/app}"
cp -R "$SOLUTION_DIR/reference/." "$APP_DIR/"
cd "$APP_DIR"
go build -o "$APP_DIR/bin/settle" ./cmd/settle
echo "reference solution applied to $APP_DIR"
