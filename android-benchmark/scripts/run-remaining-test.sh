#!/usr/bin/env bash
set -euo pipefail

benchmark_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# Use the benchmark dependency directory already installed on this host.
export PYTHONPATH="${benchmark_dir}:/tmp/webviewbench-pytest-packages${PYTHONPATH:+:${PYTHONPATH}}"
exec /usr/bin/python3 -m webviewbench.run test \
  --config "${benchmark_dir}/benchmark.remaining.yaml"
