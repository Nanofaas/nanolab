import typer
from typer.testing import CliRunner

from nanolab.cli.calibration import install_calibration_commands


def test_invalid_config_creates_no_evidence_directory(tmp_path):
    config = tmp_path / "invalid.yaml"
    config.write_text("control_plane_image: test\nquotas: [-1]\n")
    run_dir = tmp_path / "run"
    app = typer.Typer()
    install_calibration_commands(app)
    result = CliRunner().invoke(
        app,
        [
            "calibrate",
            "run",
            str(config),
            "--run-dir",
            str(run_dir),
            "--nanofaas-root",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert not run_dir.exists()
