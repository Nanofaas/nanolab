"""Delegate the core API pilot to one explicitly trusted platform checkout."""

import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer


def conformance(
    platform_root: Annotated[
        Path,
        typer.Option(help="Trusted platform checkout whose core_contract.py will run."),
    ],
    target_revision: Annotated[str, typer.Option(help="Full server Git SHA.")],
    base_url: Annotated[str, typer.Option(help="Running disposable control plane.")],
    output: Annotated[
        Path, typer.Option(help="New JSON report in an existing directory.")
    ],
    upstream_url: Annotated[str | None, typer.Option(help="External echo URL.")] = None,
) -> None:
    """Check a running server against the platform's core contract."""
    script = platform_root.resolve() / "scripts/core_contract.py"
    if not script.is_file() or script.resolve() != script:
        raise typer.BadParameter(
            "A regular scripts/core_contract.py is required",
            param_hint="--platform-root",
        )
    argv = [
        sys.executable,
        "-I",
        str(script),
        "--target-revision",
        target_revision,
        "--base-url",
        base_url,
        "--output",
        str(output),
    ]
    if upstream_url is not None:
        argv.extend(("--upstream-url", upstream_url))
    status = subprocess.run(argv, check=False).returncode
    if status:
        raise typer.Exit(status if status > 0 else 1)
