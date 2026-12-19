"""Collect exploratory resource profiles and recompute held-out errors offline."""

import json
from pathlib import Path
from typing import Annotated

import typer
import yaml

from nanolab.calibration.analysis import analyze
from nanolab.calibration.config import CalibrationConfig
from nanolab.calibration.runner import collect


def install_calibration_commands(app: typer.Typer) -> None:
    """Register collection and offline analysis without legacy profile writes."""
    calibration = typer.Typer(
        help="Measure warm-container concurrency, CPU and congestion."
    )

    @calibration.command("azure")
    def azure_command(
        config: Path,
        environment: Annotated[Path, typer.Option()],
        run_dir: Annotated[Path, typer.Option()],
        nanofaas_root: Annotated[Path, typer.Option()],
        functions_root: Annotated[
            Path | None,
            typer.Option(
                help="Trusted catalog. Runs its committed scripts/prepare.py."
            ),
        ] = None,
    ) -> None:
        """Run five Rust workloads on an owned Azure Spot stack/loadgen pair."""
        from nanolab.calibration.azure import run_azure
        from nanolab.calibration.rust import RustCalibrationConfig
        from nanolab.config.environment import EnvironmentConfig

        try:
            run_azure(
                RustCalibrationConfig.model_validate(
                    yaml.safe_load(config.read_text())
                ),
                EnvironmentConfig.model_validate(
                    yaml.safe_load(environment.read_text())
                ),
                run_dir.resolve(),
                nanofaas_root.resolve(),
                functions_root=functions_root.resolve() if functions_root else None,
            )
        except (ValueError, RuntimeError, OSError) as error:
            raise typer.BadParameter(str(error)) from error
        typer.echo(str(run_dir / "results" / "report.md"))

    @calibration.command("run")
    def run_command(
        config: Path,
        run_dir: Annotated[Path, typer.Option()],
        nanofaas_root: Annotated[
            Path | None,
            typer.Option(help="Record this checkout's Git commit as context."),
        ] = None,
    ) -> None:
        try:
            settings = CalibrationConfig.model_validate(
                yaml.safe_load(config.read_text())
            )
            root = nanofaas_root.resolve() if nanofaas_root is not None else None
            result = collect(settings, run_dir.resolve(), root)
        except (ValueError, RuntimeError, OSError) as error:
            raise typer.BadParameter(str(error)) from error
        typer.echo(
            json.dumps(
                {"status": result["status"], "report": str(run_dir / "report.md")}
            )
        )

    @calibration.command("analyze")
    def analyze_command(run_dir: Path) -> None:
        try:
            result = analyze(run_dir)
        except (ValueError, OSError) as error:
            raise typer.BadParameter(str(error)) from error
        typer.echo(
            json.dumps(
                {"status": result["status"], "errors": result["errors"]}, indent=2
            )
        )

    app.add_typer(calibration, name="calibrate")
