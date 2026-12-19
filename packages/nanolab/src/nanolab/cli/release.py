"""Use a platform distribution or prepare a historical monorepo version.

`release prepare` requires a clean checkout, writes the requested version into
the tool's version files, and prints the paths it touched so they can be
committed before the release workflow runs.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Annotated

import typer
import yaml

from nanolab.release.model import git_state
from nanolab.release.versioning import prepare_version
from nanolab.workspace.paths import default_tool_paths


def _bad_parameter(error: Exception) -> typer.BadParameter:
    return typer.BadParameter(str(error))


def install_release_commands(app: typer.Typer) -> None:
    """Register local release planning and version preparation."""
    release = typer.Typer(
        help="Verify or build a platform profile, or prepare a historical release."
    )

    @release.command("plan")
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
        from nanolab.release.profile import consume_profile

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

    @release.command("run")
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
    ) -> None:
        """Verify one distribution on this Docker worker, building only with --build."""
        from nanolab.release.profile import consume_profile

        try:
            result = consume_profile(
                profile_root,
                profile,
                architecture,
                tag,
                distribution=distribution,
                run=True,
                build=build,
                output=output,
            )
        except (
            OSError,
            ValueError,
            yaml.YAMLError,
            subprocess.SubprocessError,
        ) as error:
            raise _bad_parameter(error) from error
        typer.echo(json.dumps(result, sort_keys=True, indent=2))

    @release.command("prepare")
    def prepare_command(version: str = typer.Argument(...)) -> None:
        paths = default_tool_paths()
        source = git_state(paths.nanofaas_root)
        if not source.clean:
            raise typer.BadParameter("release preparation requires a clean Git tree")
        try:
            updated = prepare_version(paths.nanofaas_root, version)
        except (FileNotFoundError, PermissionError, RuntimeError, ValueError) as error:
            raise _bad_parameter(error) from error
        for path in updated:
            typer.echo(path.relative_to(paths.nanofaas_root))
        typer.echo(
            "Commit the prepared version changes before running the release workflow."
        )

    app.add_typer(release, name="release")
