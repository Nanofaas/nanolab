#!/usr/bin/env bash
# test-pure.sh PACKAGE: the pure tests of one package, spread over four processes.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
package=$1
config=packages/$package/pyproject.toml
export NANOFAAS_ROOT=

# Test ids are relative to the package: pytest's root is where its config is.
pytest -c "$config" "packages/$package/tests" -m 'not nanofaas' --no-cov \
  --collect-only -q >"$tmp/collected" || { cat "$tmp/collected"; exit 1; }
grep '::' "$tmp/collected" |
  awk -v out="$tmp" -v package="packages/$package/" \
    '{ print package $0 > (out "/part-" NR % 4) }'

# Bash 5.3 makes background jobs ignore Ctrl-C, which the interruption tests send.
part() {
  COVERAGE_FILE="$tmp/.coverage.$1" env --default-signal=INT pytest -c "$config" "@$tmp/part-$1" \
    -o "cache_dir=$tmp/cache-$1" --cov-config="$config" --cov-fail-under=0
}

workers=()
for number in 0 1 2 3; do
  part "$number" >"$tmp/$number.log" 2>&1 &
  workers+=($!)
done
status=0
for worker in "${workers[@]}"; do wait "$worker" || status=1; done
cat "$tmp"/?.log
if ((status)); then exit 1; fi

# pytest-cov appends the source-dependent contracts to this combined file later.
for number in 0 1 2 3; do test -s "$tmp/.coverage.$number"; done
coverage combine --rcfile="$config" "$tmp"
