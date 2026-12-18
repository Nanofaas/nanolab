"""Consume Gradle reports through the public release CLI without source catalogs."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nanolab.app.main import app
from nanolab.release import catalog_assembly as worker
from tests.release.test_catalog_assembly import image_id, write_report
from tests.release.test_catalog_plan import snapshot, write


@pytest.fixture
def platform(tmp_path, monkeypatch):
    root = tmp_path / "platform"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    pins = {
        role: {
            "git": f"https://example.org/{role}",
            "rev": digit * 40,
            "version": "1.2.3",
        }
        for role, digit in zip(("java", "sdks", "functions"), "abc", strict=True)
    }
    write(root, "bom.yaml", {"schemaVersion": 1, "sources": pins})
    for flavor in ("jvm", "native", "default"):
        mode = "native" if flavor == "native" else "jvm"
        server = {"modules": [], "build": {"mode": mode, "variant": "v"}}
        if flavor != "default":
            server["container"] = {"image": "server"}
        recipe = {
            "schemaVersion": 3,
            "name": f"release-{flavor}",
            "registry": {"repository": "localhost:5000/test", "tag": "local"},
            "controlPlane": server,
            "functions": [
                {"name": "new", "sdk": "future", "container": {"image": "new"}}
            ],
        }
        write(
            root,
            f"recipes/release/{flavor}.yaml",
            "# untouched\n" + yaml.safe_dump(recipe),
        )
    snapshot(root)
    monkeypatch.setattr(worker, "_gradle", lambda *_: pytest.fail("unrequested build"))
    monkeypatch.setattr(
        worker, "_docker", lambda *_: pytest.fail("unexpected Docker call")
    )
    return root


def request(root, command, *args, flavor="jvm", arch="arm64"):
    return CliRunner().invoke(
        app,
        [
            "release",
            command,
            "--profile-root",
            str(root),
            "--profile",
            f"recipes/release/{flavor}.yaml",
            "--tag",
            "candidate",
            "--architecture",
            arch,
            *map(str, args),
        ],
    )


def export(platform, flavor="jvm", arch="arm64"):
    folder = platform.parent / "export"
    shutil.copytree(platform / "recipes", folder / "recipes")
    shutil.copyfile(platform / "bom.yaml", folder / "bom.yaml")
    output = platform.parent / "prebuilt"
    data = write_report(
        platform, platform / f"recipes/release/{flavor}.yaml", output, "candidate"
    )
    # The plugin stages the clean, pinned Java source locally on release workers.
    data["components"][0]["source"]["local"] = True
    data["architecture"] = arch
    write(output, "distribution.json", data)
    write(folder, "platform-revision", data["source"]["revision"])
    return folder, output / "distribution.json", data


@pytest.mark.parametrize("arch", ["arm64", "amd64"])
@pytest.mark.parametrize("flavor", ["jvm", "native", "default"])
def test_profile_without_checkout(platform, monkeypatch, flavor, arch):
    root, report, data = export(platform, flavor, arch)
    monkeypatch.setenv("PATH", "")
    plan = request(root, "plan", "--distribution", report, flavor=flavor, arch=arch)
    assert plan.exit_code == 0, (plan.output, plan.exception)
    assert json.loads(plan.output)["architecture"] == arch
    inspected = []

    def inspect(*args):
        assert args[:2] == ("image", "inspect")
        inspected.append(args[-1])
        return f"linux|{arch}|{image_id(args[-1])}"

    monkeypatch.setattr(worker, "_docker", inspect)
    result = request(root, "run", "--distribution", report, flavor=flavor, arch=arch)
    assert result.exit_code == 0, (result.output, result.exception)
    receipt = json.loads(result.output)
    assert receipt["platformCommit"] == data["source"]["revision"]
    assert (
        receipt["distributionSha256"]
        == "sha256:" + hashlib.sha256(report.read_bytes()).hexdigest()
    )
    assert len(inspected) == (1 if flavor == "default" else 2)
    assert receipt["images"]["localhost:5000/test/new:candidate"] == image_id(
        "localhost:5000/test/new:candidate"
    )


@pytest.mark.parametrize(
    "error",
    [
        "arch",
        "escape",
        "checksum",
        "source",
        "tag",
        "recipe",
        "missing",
        "pin",
        "duplicate",
        "local-source",
        "duplicate-file",
        "missing-pin",
        "daemon",
        "absent",
    ],
)
def test_never_rebuild_rejected_input(platform, monkeypatch, error):
    root, report, data = export(platform)
    server, function = data["components"]
    if error == "arch":
        data["architecture"] = "amd64"
    elif error == "escape":
        server["files"][0]["path"] = "../app.jar"
        write(report.parent.parent, "app.jar", "sample")
    elif error == "checksum":
        server["files"][0]["sha256"] = "0" * 64
    elif error == "source":
        data["source"]["revision"] = "a" * 40
    elif error == "tag":
        data["tag"] = "other"
    elif error == "recipe":
        data["recipe"]["sha256"] = "b" * 64
    elif error == "missing":
        function["image"] = None
    elif error == "pin":
        function["sdkSource"]["revision"] = "f" * 40
    elif error == "duplicate":
        data["components"].append(function)
    elif error == "local-source":
        function["source"]["local"] = True
    elif error == "duplicate-file":
        function["mode"] = "container"
        function["artifact"] = server["artifact"]
        function["files"] = server["files"]
    elif error == "missing-pin":
        write(root, "bom.yaml", {"sources": {}})
    elif error == "daemon":
        monkeypatch.setattr(
            worker, "_docker", lambda *args: f"linux|amd64|{image_id(args[-1])}"
        )
    else:

        def absent(*args):
            raise subprocess.CalledProcessError(1, args)

        monkeypatch.setattr(worker, "_docker", absent)
    write(report.parent, report.name, data)
    result = request(root, "run", "--distribution", report)
    assert result.exit_code == 2, (result.output, result.exception)
    assert "image" in result.output.lower() or error not in ("absent", "daemon")


def test_explicit_build_keeps_original_profile_and_uses_one_task(platform, monkeypatch):
    output = platform.parent / "new"
    monkeypatch.setenv("NANOFAAS_PLUGIN_DIR", "/overridden")
    monkeypatch.setenv("ORG_GRADLE_PROJECT_recipeBuilder", "host")
    calls = []
    original = (platform / "recipes/release/jvm.yaml").read_bytes()

    def gradle(root, args, env):
        assert root != platform
        assert "NANOFAAS_PLUGIN_DIR" not in env
        assert "ORG_GRADLE_PROJECT_recipeBuilder" not in env
        calls.append(args[1])
        opts = dict(a[2:].split("=", 1) for a in args if a.startswith("-P"))
        profile = Path(opts["recipe"])
        assert profile.read_bytes() == original
        assert opts["recipeArchitecture"] == "arm64"
        assert opts["recipeTag"] == "candidate"
        if args[1] == "assembleRecipe":
            write_report(root, profile, Path(opts["recipeOutput"]), "candidate")

    def docker(*args):
        if args[0] == "info":
            return "linux|arm64"
        if args[1] == "ls":
            return ""
        assert args[1] == "inspect"
        return f"linux|arm64|{image_id(args[-1])}"

    monkeypatch.setattr(worker, "_gradle", gradle)
    monkeypatch.setattr(worker, "_docker", docker)
    monkeypatch.setattr(worker.platform, "machine", lambda: "arm64")
    assert request(platform, "plan").exit_code == 0
    assert calls == []
    result = request(platform, "run", "--build", "--output", output)
    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == ["assembleRecipe"]
    assert Path(json.loads(result.output)["distribution"]).is_file()
    assert request(platform, "plan", "--validate").exit_code == 0
    assert calls == ["assembleRecipe", "validateRecipe"]


def test_prebuilt_cannot_request_build(platform):
    root, report, _ = export(platform)
    assert request(root, "run", "--distribution", report, "--build").exit_code == 2
    assert request(root, "plan", "--distribution", report, "--validate").exit_code == 2
    assert request(root, "run").exit_code == 2
