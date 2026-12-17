"""Plan or assemble catalog images locally or prepare a historical monorepo version.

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
        help="Plan and assemble local catalog images or prepare a monorepo release."
    )

    @release.command("plan")
    def plan_command(
        bom: Annotated[Path, typer.Option()],
        nanofaas_root: Annotated[Path, typer.Option()],
        functions_root: Annotated[Path, typer.Option()],
        sdks_root: Annotated[Path, typer.Option()],
    ) -> None:
        """Check pinned Java and catalog sources offline and print the image plan."""
        from nanolab.release.catalog_plan import plan_catalog_release

        try:
            plan = plan_catalog_release(bom, nanofaas_root, functions_root, sdks_root)
        except (
            OSError,
            ValueError,
            yaml.YAMLError,
            subprocess.SubprocessError,
        ) as error:
            raise _bad_parameter(error) from error
        typer.echo(json.dumps(plan, sort_keys=True, indent=2))

    @release.command("assemble")
    def assemble_command(
        platform_root: Annotated[Path, typer.Option()],
        nanofaas_root: Annotated[Path, typer.Option()],
        functions_root: Annotated[Path, typer.Option()],
        sdks_root: Annotated[Path, typer.Option()],
        architecture: Annotated[
            str, typer.Option(help="Native Docker architecture, amd64 or arm64")
        ],
        flavor: Annotated[str, typer.Option(help="One group, jvm, native or default")],
        output: Annotated[
            Path, typer.Option(help="A new directory outside the source checkouts")
        ],
    ) -> None:
        """Build a local group without pushing images and print the receipt path."""
        from nanolab.release.catalog_assembly import assemble_catalog

        try:
            receipt = assemble_catalog(
                platform_root,
                nanofaas_root,
                functions_root,
                sdks_root,
                architecture,
                flavor,
                output,
            )
        except (
            OSError,
            ValueError,
            yaml.YAMLError,
            subprocess.SubprocessError,
        ) as error:
            raise _bad_parameter(error) from error
        typer.echo(str(receipt))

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
