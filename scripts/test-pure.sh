#!/usr/bin/env bash
# Keep the expensive observation simulations off the critical path of other tests.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
config=packages/nanolab/pyproject.toml
tests=packages/nanolab/tests
slow="$tests/one_shot/test_observation_workflow.py"
export NANOFAAS_ROOT=

suite() {
  local name=$1
  shift
  COVERAGE_FILE="$tmp/.coverage.$name" pytest -c "$config" "$@" -m 'not nanofaas' \
    -o "cache_dir=$tmp/cache-$name" --cov-config="$config" --cov-fail-under=0
}

suite one-shot "$slow" >"$tmp/one-shot.log" 2>&1 &
worker=$!
status=0
suite rest "$tests" --ignore="$slow" || status=1
wait "$worker" || status=1
cat "$tmp/one-shot.log"
if ((status)); then exit 1; fi

# pytest-cov appends the source-dependent contracts to this combined file later.
test -s "$tmp/.coverage.one-shot"
test -s "$tmp/.coverage.rest"
coverage combine --rcfile="$config" "$tmp"
