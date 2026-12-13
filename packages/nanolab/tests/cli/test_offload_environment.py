import pytest
import yaml
from typer.testing import CliRunner

from nanolab.app.main import app


@pytest.mark.parametrize("command", ["run", "plan"])
def test_offload_without_a_distinct_cloud_is_a_usage_error(tmp_path, command):
    """It escaped as a traceback from inside provisioning or plan compilation."""
    scenario, environment = tmp_path / "offload.yaml", tmp_path / "env.yaml"
    scenario.write_text(
        yaml.safe_dump(
            {
                "workflow": "offload-loadtest",
                "backend": "k8s",
                "functions": ["word-stats-java", "json-transform-java"],
            }
        )
    )
    # external: nothing is ever launched, whatever the check does.
    environment.write_text(
        yaml.safe_dump({"provider": "external", "roles": {"stack": {"host": "edge"}}})
    )

    result = CliRunner().invoke(
        app, [command, str(scenario), "--environment", str(environment)]
    )

    assert result.exit_code == 2, result.output
    assert "distinct edge and cloud" in result.output
