"""Keep pilot evidence reproducible without copying source or credentials."""

import gzip
import hashlib
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
COLLECT = runpy.run_path(str(ROOT / "scripts/evolution-collect-evidence.py"))["collect"]


def test_collect_preserves_raw_bytes_and_excludes_credentials(tmp_path):
    workspace = tmp_path / "workspace"
    run = workspace / "runs/recipe-fixture"
    run.mkdir(parents=True)
    raw = b'{"status":"passed"}  '
    (run / "run-metadata.json").write_bytes(raw)
    (run / "selected-kubeconfig.json").write_text("private credential fixture")
    source = run / "recipe/source"
    source.mkdir(parents=True)
    (source / "build-metadata.json").write_text("must not copy source")
    output = tmp_path / "evidence"
    manifest = COLLECT(workspace, output)
    assert manifest == {"run-metadata.json": hashlib.sha256(raw).hexdigest()}
    assert gzip.decompress((output / "run-metadata.json.gz").read_bytes()) == raw
    assert sorted(p.name for p in output.iterdir()) == [
        "run-metadata.json.gz",
        "sha256.json",
    ]
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        COLLECT(workspace, output)


def test_collect_rejects_an_allowlisted_symlink(tmp_path):
    workspace = tmp_path / "workspace"
    run = workspace / "runs/recipe-fixture"
    run.mkdir(parents=True)
    secret = tmp_path / "secret"
    secret.write_text("private credential fixture")
    (run / "build-metadata.json").symlink_to(secret)
    with pytest.raises(ValueError, match="Refusing artifact symlink"):
        COLLECT(workspace, tmp_path / "evidence")
