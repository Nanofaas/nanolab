# Standalone distribution replay recipe — prepared, not executed

These commands reproduce the local distribution CLI workflow using the recorded
Java client for both server implementations. They are **not executed by this
evidence task**. Wait for the coordinator to release the server ports and identify
a stable installed candidate; frozen v3 is now undergoing its final validation.
No claim that these commands passed or identify final source bytes is made.

The four existing recorded CLI runs used verified artifact bytes with exported
profiles and the source-root environment unset, but distribution reports lived
under a temporary platform checkout/build. They remain valid bounded evidence of
that checkpoint. The standalone copies described by `standalone-distributions.json`
are a distinct physical-separation check. No source tree or build is needed by the
commands below. Docker and the already-loaded function image are runtime
prerequisites; no image pull/build commands are added here.

Run from an operator shell after the coordinator releases ports. Supply an absolute
path to the stable **installed** `nanolab` executable and the real Java executable
(the latter must not be the recording wrapper). Each invocation gets its own fresh
workspace and recorder. The exported profile metadata is copied from the retained
capture; no source checkout is used as `--profile-root`.

```bash
set -euo pipefail
: "${NANOLAB_REPLAY_CANDIDATE:?Set absolute installed stable nanolab executable}"
: "${NANOLAB_REPLAY_REAL_JAVA:?Set absolute real Java executable}"
test -x "$NANOLAB_REPLAY_CANDIDATE"
test -x "$NANOLAB_REPLAY_REAL_JAVA"
replay_repo=/home/michele/Documents/nanolab
replay_evidence="$replay_repo/docs/testing/evolution-20261223"
replay_java=/tmp/nanolab-evolution-standalone-distributions/java/distribution.json
replay_rust=/tmp/nanolab-evolution-standalone-distributions/rust/distribution.json

# Check the exact standalone report identities recorded by the coordinator.
printf '%s  %s\n' \
  549d53116fd352b5139c7a4b719bcd165db3aa7835cdaf55301598d7166eab2c "$replay_java" \
  7e4abb8fe2fe273fc5162d34d5129aadafb7d2baa0f49b323bb82e6ccddb1032 "$replay_rust" \
  | sha256sum --check -

replay_one() (
  replay_impl=$1
  replay_report=$2
  replay_workspace=$(mktemp -d "/tmp/nanolab-standalone-cli-${replay_impl}.XXXXXXXX")
  cp -R "$replay_evidence/evidence/cli-distributions/profiles" "$replay_workspace/profiles"
  mkdir -p "$replay_workspace/java-recorder/bin" "$replay_workspace/cli"
  cp "$replay_repo/scripts/evolution-record-java-cli.py" "$replay_workspace/java-recorder/bin/java"
  chmod +x "$replay_workspace/java-recorder/bin/java"
  printf '%s\n' "$replay_workspace"
  cd "$replay_workspace"
  # The workflow validates referenced distribution files and stages them locally.
  # Always select the official Java CLI, including against the Rust server.
  set +e
  env -u NANOFAAS_ROOT -u PYTHONPATH \
    PYTHONNOUSERSITE=1 \
    NANOLAB_WORKSPACE="$replay_workspace" \
    JAVA_HOME="$replay_workspace/java-recorder" \
    PATH="$replay_workspace/java-recorder/bin:$PATH" \
    NANOLAB_REAL_JAVA="$NANOLAB_REPLAY_REAL_JAVA" \
    NANOLAB_CLI_EVIDENCE="$replay_workspace/cli" \
    "$NANOLAB_REPLAY_CANDIDATE" run cli-contract-container.yaml \
      --environment local.yaml \
      --profile-root "$replay_workspace/profiles" \
      --distribution "$replay_report" \
      --cli-distribution "$replay_java" \
      > "$replay_workspace/workflow.log" 2>&1
  replay_status=$?
  set -e
  printf '%s\n' "$replay_status" > "$replay_workspace/returncode.txt"
  printf 'Recorded %s exit=%s workspace=%s\n' "$replay_impl" "$replay_status" "$replay_workspace"
  return "$replay_status"
)

replay_one java "$replay_java"
replay_one rust "$replay_rust"
```

This recipe stops after a failed workflow. Retain its workspace rather than
rerunning over the same files. Successful workflow exit does not prove output
parity, implementation identity, complete cleanup or performance equivalence.
The recorder captures command argv/status/stdout/stderr, not temporary `--file`
contents. Retain the same explicit input-evidence limitation as the existing CLI
comparison unless a separately reviewed capture mechanism supplies those bytes.

The coordinator's process-identity observer must capture each server **during its
owned run**, before release. Existing v1 process receipts cannot attest a later
replay. After the run is complete and its identity receipt is available, use the
existing `evolution-cli-output.py capture` command with the new workspace `/cli`,
a new evidence target, and that new identity receipt. It freezes original JSON
mtime order before copying; do not copy raw files first. Then compare new captures
with the original baseline and v1 captures, preserving unexplained FAILs. Neither
new reports nor pilot metrics should overwrite earlier checkpoint artifacts.
