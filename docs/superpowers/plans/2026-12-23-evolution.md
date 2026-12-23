# NanoLab evolutionary refactoring Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Demonstrate shared policy with a single implementation while preserving the complete NanoLab capability inventory and Java/Rust contracts.

**Architecture:** Keep application policy below entry points and resource behavior in tasks using existing Sonata primitives. Retain dedicated experiment modules. Extend reuse only after two real consumers and the ordered pilots verify it.

**Tech Stack:** Python 3.12, Sonata 0.7.1, uv lock, pytest, Ruff, basedpyright, import-linter, Docker, Kubernetes, Java and Rust BOM inputs.

**Spec:** User's seven-section goal in this conversation; frozen measurement protocol at `docs/testing/evolution-20261223/protocol.md`.

## Global constraints

- NanoFaaS is read-only; stop and consult the user if a source change is necessary.
- No pins changed, no remote mutations, no paid resources, preserve preexisting work.
- Baseline before production edits; characterization before each changed path.
- Pilot order: deployment container, autoscaling container, deployment Kubernetes.
- No completion claim while mandatory evidence is missing or failing.

## Review focus

- Partial sampler acquisition must release only owned resources in reverse order.
- Cancellation plus cleanup failure must retain the primary exception.
- Preview/event title differences must not strand TUI rows.
- Distribution and external access must not silently acquire product sources.
- Provider and implementation identity must be verified independently of labels.

## Tasks

- [ ] Freeze inventory, tool implementation, baseline metrics and characterization evidence. Files: `docs/testing/evolution-20261223/`, `scripts/`, inventory tests under `packages/nanolab/tests/`. Verify negative inventory additions are detected.
- [ ] Characterize and minimally consolidate container deployment policies in `tasks/platform.py`, `tasks/validation/workflow.py` and corresponding plan tests. Run Java/Rust pilot and compare exact compiled dependencies and arguments.
- [ ] Characterize autoscaling reuse and sampler failures in `tasks/loadtest/` and its tests. Test timeout, partial acquisition, cancellation and secondary cleanup errors before implementing shared lifetime policy. Run second Java/Rust pilot.
- [ ] Verify Kubernetes provider differences with `plans/test_recipe_validate.py` and third pilot. Measure again; do not propagate blocked pilot changes.
- [ ] Verify installed CLI/TUI/Python access paths and central title presentation with repeated titles, reordered/skipped/error steps and narrow terminals. Add only demonstrated guards.
- [ ] Simplify verified changes, measure third snapshot, run full mandatory final matrix and CI checks; record remaining blockers, platform issues and reproducible commands.

## Execution ledger

Authorization: the user explicitly requested autonomous implementation through final verification; no plan approval pause is required.
Baseline branch created; source/dependency setup and pure baseline underway.
No production edits yet. Inventory and baseline are not yet complete.
