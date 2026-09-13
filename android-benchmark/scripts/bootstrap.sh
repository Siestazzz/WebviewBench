#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPS_DIR="$ROOT_DIR/.deps"

mkdir -p "$DEPS_DIR"
python3 -m pip install --upgrade --target "$DEPS_DIR" \
  'docker>=7.1,<8' \
  'fastapi>=0.115,<1' \
  'pydantic>=2.9,<3' \
  'PyYAML>=6,<7' \
  'uvicorn>=0.30,<1' \
  'h11>=0.16,<1' \
  'pytest>=8,<9'

echo "Project dependencies ready: $DEPS_DIR"
echo "Run: $ROOT_DIR/scripts/wvb prepare"
echo "Then: copy benchmark.example.yaml and samples.example.csv; use scripts/wvb test, scripts/wvb judge --batch ID, or scripts/wvb run"
