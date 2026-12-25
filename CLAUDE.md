# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

The standalone home for the operational tooling extracted from nanoFaaS. It is
a uv workspace with three local members:

- `packages/nanolab` — the nanoFaaS operations CLI and supporting tooling
  (console script: `nanolab`).
- `packages/edgelab` — the one-shot offloading experiments (distribution
  `nanofaas-edgelab`, console script: `edgelab`). It imports NanoLab only through
  `nanolab.api`; NanoLab never imports it. Import contracts check both.
- `packages/tui-toolkit` — shared terminal UI components, published separately
  and also consumed by other projects.
Sonata (`sonata-engine` and `sonata-tasks`) is a pinned published dependency,
not a workspace member.

Distributed presets have one canonical copy in
`packages/nanolab/src/nanolab/assets/presets/{scenarios,recipes,environments}`.
Scenario payloads are under `scenarios/payloads`; source and wheel use the same
resources. CLI inputs accept preset basenames or explicit operator paths.
`NANOLAB_WORKSPACE` (default cwd) owns custom inputs, `profiles/` and `runs/`.
Diagnostic helpers/probes live in `assets/diagnostics`. Shared execution wiring
remains in `application` from #59; recipes and validation tasks/tests have domain
directories. No `tests/tasks/migrated` category remains.

## Setup

```bash
uv sync --all-packages --all-groups
```

The toolchain (ruff, basedpyright, bandit, import-linter, pytest, pre-commit)
lives in each package's `[dependency-groups].dev`, which a sync installs. It
must stay there and not move to `[project.optional-dependencies]`: extras are
skipped by `uv run`, so the basedpyright pre-commit hook — which runs
`uv run --frozen --all-packages --all-groups basedpyright` — would fail in CI
with "Failed to spawn: basedpyright".

## The nanoFaaS checkout is read-only

Most repository-dependent commands need a nanoFaaS checkout, pointed at by
`NANOFAAS_ROOT`:

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
```

`nanolab` **reads** it (the plan and smoke workflows drive it); it must never
write to it. Pure tests run without it. Checkout contracts use the `nanofaas` marker or the
`nanofaas_root` / `nanofaas_checkout` fixtures and skip when it is unset. A supplied
invalid checkout still fails configuration. Use the CI-pinned revision for contracts.

CI checks that checkout out into `.nanofaas-source/`, which is gitignored, so
pre-commit never sees it.

## Commands

Each package is checked on its own; there is no repository-wide command that
covers them all, because their configurations differ.

```bash
# nanolab
NANOFAAS_ROOT=... uv run --frozen --all-packages --all-groups pytest -c packages/nanolab/pyproject.toml packages/nanolab/tests
uv run --frozen ruff check packages
uv run --frozen --all-packages --all-groups basedpyright --project packages/nanolab
uv run --frozen --all-packages --all-groups lint-imports --config packages/nanolab/.importlinter --no-cache

# edgelab: the same four, with packages/edgelab in place of packages/nanolab

# tui-toolkit
uv run --frozen --all-packages --all-groups pytest -c packages/tui-toolkit/pyproject.toml packages/tui-toolkit/tests
uv run --frozen --all-packages --all-groups basedpyright --project packages/tui-toolkit

# Everything CI runs, in one go
uv run pre-commit run --all-files
```

The CI pin is the `ref:` in `.github/actions/setup-workspace/action.yml`.
Keep both source references in the README and the verified runtime reference in
`packages/edgelab/tests/one_shot/test_forecast_replay.py` aligned when changing it,
and run the checkout contracts against the new revision.

Contracts may fail against a revision other than the CI pin. Verify the pinned
source first; never stash or edit the operator's NanoFaaS checkout.

## Tooling

The same stack as the sibling projects.

| Concern | Tool | Config |
| --- | --- | --- |
| Lint + format | ruff (88 cols) | `[tool.ruff]` in each package's `pyproject.toml` |
| Types | basedpyright (standard) | `[tool.basedpyright]` |
| Security | bandit | `[tool.bandit]` |
| Import layers | import-linter | `packages/*/.importlinter` |
| Coverage | pytest-cov | `[tool.coverage.report]`, `fail_under` |

Notes that are easy to get wrong:

- `SLF` (flake8-self) is part of the rule set here, as it was before the
  migration; the per-file-ignores in each package record where private access is
  deliberate.
- `tui-toolkit` supports Python 3.11, so `reportImplicitOverride` is off for it.
  nanolab is 3.12 but keeps the same setting so the two packages agree.
- The coverage threshold is declared in `[tool.coverage.report]`. From the
  workspace root, pass `--cov-config=packages/nanolab/pyproject.toml` to apply
  nanolab's branch coverage and threshold; pytest's `-c` selects pytest settings
  only. `--cov=nanolab` selects the package being measured, because a bare
  `--cov` also pulled the sibling `tui-toolkit` into nanolab's number.
- Both packages set `extend-exclude = ["build", "dist"]`: ruff's built-in
  exclude list has `dist` but not `build`.
- `reportAny`-style noise aside, bandit produces several false positives here by
  name-matching: a `shell=` keyword argument that is this project's own
  `ShellBackend`, a dict named `requests` whose `.get()` is not an HTTP call, and
  an error message containing the word "secret". Each carries a `# nosec` with
  the reason. A `# nosec` only works on the same line as the flagged statement.

## Pin discipline

`nanolab` and `edgelab` pin two packages from the Sonata repository, both to the **same
released version** on PyPI:

```toml
"sonata-engine==0.7.1"
"sonata-tasks[shell,prometheus,multipass,azure,proxmox]==0.7.1"
```

They are one lockstep pair: `sonata-tasks` carries
`Requires-Dist: sonata-engine==<its own version>`, because the two are released
from one repository under one tag and a tasks without its matching engine has no
meaning. So a bump moves **both** numbers and the engine pin inside
`sonata-tasks`, in Sonata, before this repository sees anything:

1. In Sonata, move all four version sites together — the two pyprojects, the
   `__version__` in `src/sonata_engine/__init__.py` that
   `test_dunder_version_matches_the_pyproject` compares, and the
   `sonata-engine==` pin in `packages/sonata-tasks/pyproject.toml` — then the
   lock. The release workflow publishes `sonata-engine` first and `sonata-tasks`
   after it, on a `needs:`, so a failed engine upload cannot leave a tasks on
   PyPI that pins an engine that does not exist.
2. Only then update the five pins here (the workspace `pyproject.toml` and two
   each in `packages/nanolab/pyproject.toml` and `packages/edgelab/pyproject.toml`)
   and re-lock.

Updating the pins here before the version exists on PyPI fails in `uv lock`, not
in CI.

The `nanofaas.workbench` Ansible collection (the one-shot workflows' Prometheus,
Loki, log collector, k6 and supervisor) is the other external pin, in two places
that move together: the commit in
`packages/edgelab/src/edgelab/assets/ansible/requirements.yml` (a
commit, not the tag, which can be moved) and `SUPERVISOR_IMAGE` in
`packages/edgelab/src/edgelab/workbench/install.py` (the digest from that
release's notes). A one-shot run records both in `workbench/collection.json`. `grep -c 'git+' uv.lock` returning `0` is the invariant to keep: these
used to be pinned to git revisions on two different branches, and a lock with a
git URL in it means something has reverted to that.
