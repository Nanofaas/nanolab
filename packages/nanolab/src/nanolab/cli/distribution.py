"""Plan, verify or qualify one platform distribution."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Annotated

import typer
import yaml


def _bad_parameter(error: Exception) -> typer.BadParameter:
    return typer.BadParameter(str(error))


def install_distribution_commands(app: typer.Typer) -> None:
    """Register local distribution checks."""
    commands = typer.Typer(
        help="Check a platform distribution or request a local build."
    )

    @commands.command("plan")
    def plan_command(
        profile_root: Annotated[Path, typer.Option()],
        profile: Annotated[
            Path, typer.Option(help="Original recipe relative to the profile root")
        ],
        architecture: Annotated[str, typer.Option()],
        tag: Annotated[str, typer.Option()],
        distribution: Path | None = None,
        validate: bool = False,
    ) -> None:
        """Plan a platform profile without building images."""
        from nanolab.distribution.profile import consume_profile

        try:
            plan = consume_profile(
                profile_root,
                profile,
                architecture,
                tag,
                distribution=distribution,
                run=False,
                validate=validate,
            )
        except (
            OSError,
            ValueError,
            yaml.YAMLError,
            subprocess.SubprocessError,
        ) as error:
            raise _bad_parameter(error) from error
        typer.echo(json.dumps(plan, sort_keys=True, indent=2))

    @commands.command("run")
    def run_command(
        profile_root: Annotated[Path, typer.Option()],
        profile: Annotated[
            Path, typer.Option(help="Original recipe relative to the profile root")
        ],
        architecture: Annotated[str, typer.Option()],
        tag: Annotated[str, typer.Option()],
        distribution: Path | None = None,
        build: bool = False,
        output: Path | None = None,
        qualify: Annotated[
            bool, typer.Option(help="Run an isolated QR smoke test on verified images.")
        ] = False,
        benchmark_requests: Annotated[
            int, typer.Option(min=0, help="Timed serial QR requests after --qualify.")
        ] = 0,
        environment: Annotated[
            Path | None,
            typer.Option(help="Optional Azure Spot environment for --qualify."),
        ] = None,
    ) -> None:
        """Verify one distribution locally. Only --qualify starts test containers."""
        from nanolab.application.inputs import load_environment
        from nanolab.distribution.profile import consume_profile

        try:
            if not qualify and (environment is not None or benchmark_requests):
                raise ValueError(
                    "--environment and --benchmark-requests require --qualify"
                )
            result = consume_profile(
                profile_root,
                profile,
                architecture,
                tag,
                distribution=distribution,
                run=True,
                build=build,
                output=output,
                qualification=load_environment(environment) if qualify else None,
                benchmark_requests=benchmark_requests,
            )
        except (
            OSError,
            ValueError,
            RuntimeError,
            yaml.YAMLError,
            subprocess.SubprocessError,
        ) as error:
            raise _bad_parameter(error) from error
        typer.echo(json.dumps(result, sort_keys=True, indent=2))

    app.add_typer(commands, name="distribution")
