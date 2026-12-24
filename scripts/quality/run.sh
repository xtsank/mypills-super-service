#!/bin/sh
set -eu
# The staged snapshot has no .git directory and does not need VCS stamping.
GOFLAGS="${GOFLAGS:-} -buildvcs=false"
export GOFLAGS
cd "$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
tools_dir=${LAB7_TOOLS_DIR:-"${XDG_CACHE_HOME:-$HOME/.cache}/mypills/quality-tools/gocyclo-v0.6.0-halstead-8a7839832f8f"}
mkdir -p "$tools_dir"
if [ ! -x "$tools_dir/gocyclo" ]; then
  GOBIN="$tools_dir" go install github.com/fzipp/gocyclo/cmd/gocyclo@v0.6.0
fi
if [ ! -x "$tools_dir/halstead" ]; then
  GOBIN="$tools_dir" go install github.com/luisantonioig/halstead-metrics/cmd/halstead@v0.0.0-20260908191056-8a7839832f8f
fi
exec python3 scripts/quality/check.py "$tools_dir/gocyclo" "$tools_dir/halstead"
