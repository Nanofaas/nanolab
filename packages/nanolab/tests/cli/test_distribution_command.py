import pytest
from typer.testing import CliRunner

from nanolab.app.main import app


@pytest.mark.parametrize("command", ["plan", "run"])
def test_distribution_help_exposes_only_local_operations(command):
    group = next(
        group for group in app.registered_groups if group.name == "distribution"
    )
    assert group.typer_instance is not None
    assert {c.name for c in group.typer_instance.registered_commands} == {
        "plan",
        "run",
    }
    result = CliRunner().invoke(app, ["distribution", command, "--help"])
    assert result.exit_code == 0, result.output


def test_platform_plan_has_no_source_catalog_options():
    result = CliRunner().invoke(app, ["distribution", "plan", "--help"])
    assert result.exit_code == 0
    assert "--profile-root" in result.output
    for option in ("--bom", "--nanofaas-root", "--functions-root", "--sdks-root"):
        assert option not in result.output


def test_no_release_commands():
    assert "release" not in {group.name for group in app.registered_groups}
    assert CliRunner().invoke(app, ["distribution", "prepare", "0.26.0"]).exit_code == 2
