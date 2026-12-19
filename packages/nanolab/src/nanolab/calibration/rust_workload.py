"""Export the shared Rust calibration image from a trusted functions checkout."""

import os
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from nanolab.calibration.runner import command
from nanolab.functions.catalog import resolve_function_definition


def prepare_rust_workload(root: Path, destination: Path) -> dict[str, str]:
    """Stage only committed inputs and dependencies pinned by the catalog."""
    root = root.resolve()
    git = ("git", "-C", str(root))
    if Path(command(*git, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("--functions-root must be the functions repository root")
    revision = command(*git, "rev-parse", "HEAD")
    sdk = root / ".nanofaas/sdk"
    pin = command(*git, "rev-parse", f"{revision}:.nanofaas/sdk")
    if (
        not (sdk / ".git").exists()
        or command("git", "-C", str(sdk), "rev-parse", "HEAD") != pin
    ):
        raise ValueError("Initialize the pinned SDK submodule in .nanofaas/sdk")

    with TemporaryDirectory() as work:
        source = Path(work) / "source"
        archive = Path(work) / "catalog.tar"
        command(
            *git,
            "archive",
            "-o",
            str(archive),
            revision,
            "--",
            "catalog.yaml",
            "functions",
            "scripts/prepare.py",
        )
        with tarfile.open(archive) as snapshot:
            if any(not (m.isfile() or m.isdir()) for m in snapshot):
                raise ValueError("Unexpected link or special file in functions archive")
            snapshot.extractall(source, filter="data")
        function = resolve_function_definition("one-shot-workload-rust", source)
        if (
            function.standalone is None
            or function.standalone.context != function.example_dir
        ):
            raise ValueError("Expected a standalone one-shot-workload Rust build")
        project = function.standalone.context
        try:
            subprocess.run(
                [sys.executable, "scripts/prepare.py", "one-shot-workload/rust"],
                cwd=source,
                env={**os.environ, "NANOFAAS_SDK": str(sdk)},
                timeout=600,
                capture_output=True,
                text=True,
                check=True,
            )
        except subprocess.CalledProcessError as error:
            raise RuntimeError(
                f"Rust prepare failed: {error.stderr[-2000:]}"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("Rust prepare timed out") from error

        inputs = [
            "Dockerfile",
            ".dockerignore",
            "Cargo.toml",
            "Cargo.lock",
            "src",
            ".nanofaas/config.toml",
            ".nanofaas/crates",
        ]
        if (project / "tests").is_dir():
            inputs.append("tests")
        with tarfile.open(destination, "w") as tar:
            for name in inputs:
                tar.add(project / name, arcname=name)
    return {"functions_commit": revision, "workload_sdk_commit": pin}
