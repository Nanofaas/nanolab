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
        profile_root: Path | None = None,
        profile: Path | None = None,
        architecture: str | None = None,
        tag: str | None = None,
        distribution: Path | None = None,
        validate: bool = False,
        bom: Path | None = None,
        nanofaas_root: Path | None = None,
        functions_root: Path | None = None,
        sdks_root: Path | None = None,
    ) -> None:
        """Plan one platform profile or inspect the historical catalog inventory."""
        from nanolab.release.catalog_plan import plan_catalog_release
        from nanolab.release.profile import consume_profile

        try:
            if any((bom, nanofaas_root, functions_root, sdks_root)):
                if any(
                    (profile_root, profile, architecture, tag, distribution, validate)
                ):
                    raise ValueError(
                        "Choose either a profile or the legacy catalog options"
                    )
                if not (bom and nanofaas_root and functions_root and sdks_root):
                    raise ValueError(
                        "Legacy inventory needs --bom and all three source roots"
                    )
                plan = plan_catalog_release(
                    bom, nanofaas_root, functions_root, sdks_root
                )
            else:
                if not (profile_root and profile and architecture and tag):
                    raise ValueError(
                        "Supply --profile-root, --profile, --architecture and --tag"
                    )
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
