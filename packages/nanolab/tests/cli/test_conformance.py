"""Exercise the platform-owned runner boundary without starting a server."""

import json

import pytest
from typer.testing import CliRunner

from nanolab.app.main import app


def arguments(root):
    return [
        "conformance",
        "--platform-root",
        str(root),
        "--target-revision",
        "c" * 40,
        "--base-url",
        "http://127.0.0.1:8080",
        "--output",
        str(root / "report.json"),
    ]


@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize("upstream", [None, "http://echo:8081/invoke?one=1&two=2"])
def test_platform_receives_exact_arguments_and_owns_verdict(
    tmp_path, exit_code, upstream
):
    root = tmp_path / "trusted platform"
    script = root / "scripts/core_contract.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import json, sys, pathlib\n"
        "pathlib.Path(sys.argv[sys.argv.index('--output') + 1]).write_text("
        "json.dumps(sys.argv[1:]))\n"
        f"sys.exit({exit_code})\n"
    )
    args = arguments(root)
    if upstream:
        args += ["--upstream-url", upstream]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == exit_code, result.output
    assert json.loads((root / "report.json").read_text()) == args[3:]


def test_missing_runner_is_actionable(tmp_path):
    result = CliRunner().invoke(app, arguments(tmp_path))
    assert result.exit_code == 2
    assert "core_contract.py" in result.output


def test_rejects_linked_script_outside_checkout(tmp_path):
    target = tmp_path / "other.py"
    target.write_text("raise SystemExit(3)")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/core_contract.py").symlink_to(target)
    result = CliRunner().invoke(app, arguments(tmp_path))
    assert result.exit_code == 2
    assert "core_contract.py" in result.output
