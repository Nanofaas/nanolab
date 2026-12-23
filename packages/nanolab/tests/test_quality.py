from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from nanolab.devtools import quality


def test_quality_gate_includes_console_entrypoint_import_smoke() -> None:
    entrypoint_check = dict(quality.CHECKS)["entrypoint-imports"]

    assert entrypoint_check[0] == sys.executable
    assert "nanolab.app.main" in entrypoint_check[-1]
    assert "nanolab.cli.product" in entrypoint_check[-1]
    assert "nanolab.tui.app" in entrypoint_check[-1]


def test_quality_gate_runs_every_check_from_member_root(monkeypatch) -> None:
    calls: list[tuple[list[str], Path | None]] = []

    def fake_run(command: list[str], *, check: bool, cwd: Path | None = None) -> object:
        assert check is False
        calls.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(quality.subprocess, "run", fake_run)

    quality.main()

    assert calls
    assert all(cwd == quality.MEMBER_ROOT for _, cwd in calls)


def test_quality_gate_uses_explicit_member_import_linter_config() -> None:
    import_linter_check = dict(quality.CHECKS)["import-linter"]

    assert import_linter_check == [
        "lint-imports",
        "--config",
        ".importlinter",
        "--no-cache",
    ]


def test_module_entrypoint_propagates_failures_after_running_every_check(monkeypatch):
    import runpy

    import pytest

    calls = []

    def fail_ruff(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1 if command[0] == "ruff" else 0)

    monkeypatch.setattr(quality.subprocess, "run", fail_ruff)
    with pytest.raises(SystemExit, match="Quality checks failed: ruff"):
        runpy.run_path(quality.__file__, run_name="__main__")
    assert calls == [command for _, command in quality.CHECKS]
