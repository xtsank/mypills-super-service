#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mode=${1:-test}
case "$mode" in test|load) ;; *) echo 'Usage: scripts/testing-lab8.sh [test|load]' >&2; exit 2;; esac
run_id="lab8-$(date -u +%Y%m%d%H%M%S)-$$"
export LAB8_UID="$(id -u)" LAB8_GID="$(id -g)"
export LAB8_RESULTS_DIR="$(pwd)/.tools/testing-lab8/$run_id"
mkdir -p "$LAB8_RESULTS_DIR"
dc() { docker compose -p "$run_id" -f docker-compose.testing-lab8.yaml "$@"; }
cleanup() { dc logs --no-color > "$LAB8_RESULTS_DIR/services.log" 2>&1 || true; dc down -v --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT HUP INT TERM
dc up -d --build --wait --wait-timeout 180 app
if [ "$mode" = test ]; then
  dc --profile test run --rm e2e
else
  printf 'VUs=%s\nWarmup=%s\nDuration=%s\n' "${LAB8_VUS:-64}" "${LAB8_WARMUP:-30s}" "${LAB8_DURATION:-600s}" > "$LAB8_RESULTS_DIR/parameters.txt"
  echo "Results: $LAB8_RESULTS_DIR"
  dc --profile load run --rm k6
fi
