import json
from importlib.resources import files

import pytest
import typer
from typer.testing import CliRunner

from nanolab.calibration import runner
from nanolab.cli.calibration import install_calibration_commands


@pytest.mark.parametrize("record_checkout", [False, True])
def test_local_probe_uses_packaged_sdk_pin(tmp_path, monkeypatch, record_checkout):
    config = tmp_path / "config.yaml"
    config.write_text("control_plane_image: test\n")
    run_dir = tmp_path / "run"
    args = ["calibrate", "run", str(config), "--run-dir", str(run_dir)]
    if record_checkout:
        args.extend(["--nanofaas-root", str(tmp_path)])

    def command(*argv, **kwargs):
        if argv[:2] == ("docker", "info"):
            return '{"NCPU": 8}'
        if argv[0] == "sysctl" or argv[:2] == ("docker", "ps"):
            return ""
        if record_checkout and argv == (
            "git",
            "-C",
            str(tmp_path.resolve()),
            "rev-parse",
            "HEAD",
        ):
            return "example-commit"
        if argv[:2] == ("docker", "build"):
            assert argv[-1] == str(run_dir.resolve() / "build")
            raise RuntimeError("stop at image build")
        raise AssertionError(argv)

    monkeypatch.setattr(runner, "command", command)
    app = typer.Typer()
    install_calibration_commands(app)
    result = CliRunner().invoke(app, args, catch_exceptions=False)
    assert "stop at image build" in result.output, result.output
    context = run_dir / "build"
    names = {"go.mod", "go.sum", "probe.go", "probe_test.go", "Dockerfile"}
    assert {path.name for path in context.iterdir()} == names
    for name in names:
        asset = files("nanolab").joinpath("assets/calibration", name)
        assert (context / name).read_bytes() == asset.read_bytes()

    evidence = json.loads((run_dir / "provenance.json").read_text())
    assert evidence["nanofaas_commit"] == (
        "example-commit" if record_checkout else None
    )
    assert "nanofaas_sdk_diff" not in evidence
    sdk = evidence["probe_sdk"]
    module = "github.com/Nanofaas/nanofaas-sdks/sdks/go"
    assert sdk["module"] == module
    pin = f"{module} {sdk['version']}"
    manifest = (context / "go.mod").read_text()
    assert "replace" not in manifest
    assert f"require {pin}" in manifest.splitlines()
    assert f"{pin} {sdk['checksum']}" in (context / "go.sum").read_text().splitlines()
    for name in ("probe.go", "probe_test.go"):
        assert f'"{module}/nanofaas"' in (context / name).read_text()


def test_staging_rejects_missing_sdk_archive_checksum(tmp_path, monkeypatch):
    assets = tmp_path / "assets/calibration"
    assets.mkdir(parents=True)
    for name in ("probe.go", "probe_test.go", "Dockerfile"):
        (assets / name).touch()
    pin = "github.com/Nanofaas/nanofaas-sdks/sdks/go v1.2.3"
    (assets / "go.mod").write_text(f"require {pin}\n")
    (assets / "go.sum").write_text(f"{pin}/go.mod h1:only-manifest\n")
    monkeypatch.setattr(runner, "files", lambda package: tmp_path)
    with pytest.raises(ValueError, match="Go SDK pin or checksum"):
        runner.stage_probe(tmp_path / "build")
