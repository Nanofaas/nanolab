#!/usr/bin/env bash
# test-pure.sh nanolab|edgelab: the pure tests of one package, in two parallel halves.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
package=$1
config=packages/$package/pyproject.toml
tests=packages/$package/tests
case $package in
nanolab) half="$tests/soak" ;;
edgelab) half="$tests/one_shot/test_observation_workflow.py" ;;
*) exit 2 ;;
esac
export NANOFAAS_ROOT=

suite() {
  local name=$1
  shift
  COVERAGE_FILE="$tmp/.coverage.$name" pytest -c "$config" "$@" -m 'not nanofaas' \
    -o "cache_dir=$tmp/cache-$name" --cov-config="$config" --cov-fail-under=0
}

suite half "$half" >"$tmp/half.log" 2>&1 &
worker=$!
status=0
suite rest "$tests" --ignore="$half" || status=1
wait "$worker" || status=1
cat "$tmp/half.log"
if ((status)); then exit 1; fi

# pytest-cov appends the source-dependent contracts to this combined file later.
test -s "$tmp/.coverage.half"
test -s "$tmp/.coverage.rest"
coverage combine --rcfile="$config" "$tmp"
