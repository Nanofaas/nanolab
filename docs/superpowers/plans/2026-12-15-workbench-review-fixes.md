# Workbench review fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the eleven findings of the 2026-12-15 review of `nanofaas-workbench`
v0.4.0, release 0.4.1, and move nanolab onto it with a pin that cannot change
under it.

**Architecture:** Workbench changes land on one branch of the collection
(`fix/review-findings`, from `main` f24abab), one commit per task, then a
0.4.1 release. nanolab then pins the release by commit and the supervisor by
digest, records both in each one-shot run, and checks that the supervisor is
still checking.

**Tech Stack:** Ansible 2.20 roles, Helm chart, Python 3.12 supervisor
(stdlib only), pytest; nanolab (Python 3.12, uv workspace).

**Spec:** the review findings, numbered as reported:
1. Config files under predictable `/tmp/wb-<instance>`: wiped at reboot while
   `unless-stopped` containers restart onto Docker-created empty dirs; can be
   pre-created by another local user.
2. `journal: true` binds `/var/log/journal` and `/etc/machine-id` unchecked;
   Docker creates missing sources (a directory at `/etc/machine-id`).
3. Versions are not traceable: supervisor image pinned by tag, release
   overwrites tag and tarball (`--clobber`); nanolab pins a movable git tag and
   records no workbench version in runs.
4. Supervisor API unauthenticated; DELETE or re-PUT clears a sticky fault.
5. nanolab checks `checkedAt` only at the end; a stalled check thread reads
   "healthy".
6. loadgen `script` unvalidated: unquoted in `sh -c`, path traversal in `src`.
7. loadgen reusing a `created` container never checks its exit.
8. cAdvisor hard-codes `/var/lib/docker`; log-collector has `docker_root`.
9. Pod form: loadgen `output_dir` missing on the node fails after a 120 s
   wait with a misleading message; cAdvisor pod needs the Docker socket.
10. v0.4.0 tests/docs: wrong journal error message, untested pod journal
    refusal, cursor test proves nothing, parse errors not retried, skip check
    reads the runner not the daemon, no 0.4.0 CHANGELOG, `journal` missing from
    the README table.
11. CI runs twice per PR (`push` and `pull_request`).

## Global Constraints

- Workbench: `uv run pre-commit run --all-files` and `uv run pytest -q --cov -m "not kind"` pass; supervisor coverage `fail_under = 90`.
- Workbench release: `galaxy.yml`, `roles/supervisor/defaults/main.yml`, `chart/Chart.yaml` (`version`, `appVersion`) all say `0.4.1`.
- nanolab: the usual checks (pre-commit, basedpyright, lint-imports, full suite vs baseline, CI-like run without `NANOFAAS_ROOT` and k6).
- Container form behaviour nanolab relies on is unchanged except where a finding says otherwise.
- No push, tag, release or merge without the operator's go-ahead.

## Review Focus

1. Redeploy over an existing 0.4.0 deployment (old `/tmp/wb-*` copies): deploy must still converge and undeploy must remove both locations — test in Task 1.
2. A connection user whose `$HOME` is not writable or not set — deploy fails with a message naming the path — test in Task 1.
3. `journal: true` on a host where `/etc/machine-id` is a symlink (common) — must be accepted (stat follows links) — test in Task 2.
4. Supervisor `checkedAt` absent before the first round — not a stall until the tolerance passes — test in Task 7.
5. Installed collection from an older nanolab (no ref marker) — reinstalled, not trusted — test in Task 8.

---

### Task 1: Config files in a private, persistent directory (finding 1)

**Files:**
- Create: `roles/common/tasks/config_dir.yml`
- Modify: deploy/undeploy of `prometheus`, `loki`, `log_collector`, `loadgen`; `roles/common/tasks/pod_deploy.yml`, `pod_undeploy.yml`; `roles/common/README.md`, `roles/prometheus/README.md`
- Test: `tests/integration/test_prometheus.py`, `test_loki.py`, `test_pod_roles.py`

**Interfaces:**
- Produces: `common_config_dir` fact = `<$HOME of the connection user>/.cache/nanofaas-workbench/<instance>`, created mode `0700`; every former `/tmp/wb-<instance>` path uses it.

- [ ] Step 1: failing tests: after deploy the rendered config is under `~/.cache/nanofaas-workbench/<name>` with mode `0700` and nothing exists at `/tmp/wb-<name>`; undeploy removes both the new dir and a stale `/tmp/wb-<name>`; an unset `HOME` fails with `cannot place the config of <name>`.
- [ ] Step 2: run them, see them fail.
- [ ] Step 3: `config_dir.yml` reads `$HOME` with `ansible.builtin.command` (`sh -c 'printf %s "$HOME"'`), asserts it is absolute, creates the dir `0700`; replace every `/tmp/wb-` use; undeploy also removes the legacy `/tmp/wb-<name>`.
- [ ] Step 4: tests pass; commit `Keep config files in a private directory that survives reboots`.

### Task 2: Check the journal sources before binding them (findings 2, 10a, 10b)

**Files:** Modify `roles/log_collector/tasks/deploy.yml`; Test `tests/integration/test_pod_roles.py`, `tests/test_vars_validation.py` or a new `tests/integration/test_log_collector_journal.py`.

- [ ] Step 1: failing tests: pod form + `journal: true` fails with `config.journal is supported only in container form` before helm runs; container form with a `journal_root` override pointing at a missing dir fails with `needs a persistent journal at`.
- [ ] Step 2: run, fail.
- [ ] Step 3: split the assert; `stat` `/var/log/journal` (must be a dir) and `/etc/machine-id` (must be a regular file, links followed) when journal is on. Paths come from role defaults `log_collector_journal_dir`, `log_collector_machine_id` so tests can point them elsewhere.
- [ ] Step 4: pass; commit `Refuse journal mounts whose sources are missing`.

### Task 3: loadgen script name and created-container exit (findings 6, 7)

**Files:** Modify `roles/loadgen/tasks/deploy.yml`; Test `tests/integration/test_loadgen.py`, `tests/test_vars_validation.py`.

- [ ] Step 1: failing tests: `script: "../x.js"` and `script: "a b.js"` fail with `script must be a bundled file name`; a pre-created (never started) container that exits non-zero fails deploy with `k6 exited`.
- [ ] Step 2: run, fail.
- [ ] Step 3: assert `script is match('^[A-Za-z0-9][A-Za-z0-9._-]*\Z')`; `| quote` it in the command; wait/exit checks run whenever this deploy started the container (`not exists or Status == 'created'`).
- [ ] Step 4: pass; commit `Validate the loadgen script and check every container it starts`.

### Task 4: cAdvisor docker_root, pod-form diagnostics (findings 8, 9)

**Files:** Modify `roles/cadvisor/tasks/deploy.yml`, `chart/templates/cadvisor.yaml`, `chart/values.yaml`, `roles/loadgen/tasks/deploy.yml`, READMEs of cadvisor and loadgen; Test `tests/test_chart.py`, `tests/integration/test_pod_roles.py`.

- [ ] Step 1: failing tests: chart renders cAdvisor's docker volume from `cadvisor.docker_root`; container form mounts `<docker_root>:/var/lib/docker:ro`; a loadgen pod stuck `Pending` fails with `did not start` and names `output_dir` and `node_name`.
- [ ] Step 2: run, fail.
- [ ] Step 3: thread `instance.config.docker_root | default('/var/lib/docker')`; wrap the pod wait in block/rescue with that message; README: cAdvisor pod form needs Docker on the node.
- [ ] Step 4: pass; commit `Let cAdvisor follow docker_root and explain a loadgen pod that never starts`.

### Task 5: Journal test, docs, CI trigger, supervisor note (findings 4, 10c–g, 11)

**Files:** Modify `tests/integration/test_log_collector.py`, `CHANGELOG.md`, `roles/log_collector/README.md`, `roles/supervisor/README.md`, `.github/workflows/ci.yml`.

- [ ] Step 1: cursor test asserts each of the 50 executionIds appears exactly once after `docker restart`; the poll catches `(OSError, ValueError, KeyError, TypeError)`; skip when `docker info` reports Docker Desktop or rootless.
- [ ] Step 2: docs: `journal` row in the table; CHANGELOG 0.4.0 entry; supervisor README "Security": unauthenticated API, loopback by default, DELETE/re-PUT resets a target's fault, so bind it only where every client is trusted.
- [ ] Step 3: CI `on: push: branches: [main]` plus `pull_request`.
- [ ] Step 4: pre-commit and tests pass; commit `Prove the journal cursor and document 0.4.0`.

### Task 6: Release 0.4.1 that cannot be overwritten (finding 3, workbench side)

**Files:** Modify `galaxy.yml`, `roles/supervisor/defaults/main.yml`, `chart/Chart.yaml`, `pyproject.toml` (if versioned), `CHANGELOG.md`, `.github/workflows/release.yml`; Test `tests/test_release.py`.

- [ ] Step 1: failing test in `test_release.py`: the release workflow has no `--clobber` and refuses an existing release and an existing image tag.
- [ ] Step 2: run, fail.
- [ ] Step 3: release job fails if `gh release view` succeeds; image job fails if `docker buildx imagetools inspect` finds the tag; bump all version sites to 0.4.1; CHANGELOG 0.4.1.
- [ ] Step 4: pass; commit `Release 0.4.1, refusing to overwrite a published one`.
- [ ] Step 5 (operator go-ahead): push branch, merge, tag `v0.4.1`, read the image digest from the release notes.

### Task 7: nanolab — a stalled supervisor is not healthy (finding 5)

**Files:** Modify `packages/nanolab/src/nanolab/one_shot/supervision.py` (`_poll_workbench`); Test `packages/nanolab/tests/one_shot/test_supervision.py`.

**Interfaces:** Produces `SUPERVISOR_STALE_SECONDS = 15` (3 × the supervisor's default 5 s interval) in `one_shot/supervision.py`.

- [ ] Step 1: failing tests: a status whose `checkedAt` is older than 15 s counts like an unreachable supervisor (liveness row `stalled`, raises after the tolerance); `checkedAt: null` is tolerated the same way.
- [ ] Step 2: run, fail. Step 3: implement. Step 4: pass, mutate, commit `Treat a supervisor that stopped checking as unreachable`.

### Task 8: nanolab — pin 0.4.1 by commit and digest, record it (finding 3, nanolab side)

**Files:** Modify `packages/nanolab/src/nanolab/tasks/infra/ansible_assets/requirements.yml`, `workbench/install.py`, `workbench/platform.py` (supervisor `image`), the one-shot preflight that installs; Test `tests/workbench/test_install.py`, `tests/workbench/test_platform.py`.

**Interfaces:** `requirements.yml` `version:` = 40-hex commit of `v0.4.1`; `install.py` writes `<collections>/.nanolab-workbench-ref` after a verified install and reinstalls when it differs; `<run>/workbench/collection.json` = `{"ref": <sha>, "version": "0.4.1", "supervisorImage": <ref@digest>}`.

- [ ] Step 1: failing tests: no marker → reinstall; marker of another ref → reinstall; supervisor member config carries the digest image; preflight writes `collection.json`.
- [ ] Step 2: run, fail. Step 3: implement. Step 4: pass; full suite, CI-like run; commit `Pin workbench 0.4.1 by commit and digest and record it per run`.
- [ ] Step 5: add the workbench to CLAUDE.md "Pin discipline" and a column in `docs/nanofaas-revisions.md`; commit.
