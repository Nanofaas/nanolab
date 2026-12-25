"""The built wheels plan an experiment away from any checkout of this repository."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests.catalog_fixture import make_function

PACKAGES = Path(__file__).resolve().parents[2]


def run(*command, **options):
    result = subprocess.run(
        [str(part) for part in command],
        capture_output=True,
        text=True,
        check=False,
        **options,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_presets_are_found_outside_a_checkout(tmp_path):
    installed, operator = tmp_path / "installed", tmp_path / "operator"
    operator.mkdir()
    for name in ("nanolab", "edgelab"):
        source = tmp_path / name
        shutil.copytree(
            PACKAGES / name,
            source,
            ignore=shutil.ignore_patterns("tests", "*.egg-info", "__pycache__"),
        )
        run(
            "uv",
            "build",
            "-q",
            "--wheel",
            "--offline",
            "--no-sources",
            source,
            "-o",
            tmp_path,
        )
    run(
        "uv",
        "pip",
        "install",
        "-q",
        "--offline",
        "--no-deps",
        "--target",
        installed,
        *tmp_path.glob("*.whl"),
    )
    nanofaas = tmp_path / "nanofaas"
    make_function(nanofaas, "one-shot-workload", "rust")
    for marker in ("build.gradle", "settings.gradle"):
        (nanofaas / marker).touch()
    environment = {
        **os.environ,
        "PYTHONPATH": str(installed),
        "NANOFAAS_ROOT": str(nanofaas),
    }
    environment.pop("NANOLAB_WORKSPACE")
    where = run(
        sys.executable,
        "-c",
        "import edgelab, nanolab; print(edgelab, nanolab)",
        cwd=operator,
        env=environment,
    )
    assert where.count(str(installed)) == 2
    planned = run(
        sys.executable,
        installed / "bin/edgelab",
        "plan",
        "one-shot-calibration.yaml",
        "--environment",
        "multipass-one-shot.yaml.example",
        cwd=operator,
        env=environment,
    )
    assert "Independent one-shot service calibration" in planned
    assert list(operator.iterdir()) == []
