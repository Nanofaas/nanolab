"""Exercise the local release command with real Git trees and fake build tools."""

import hashlib
import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nanolab.app.main import app
from tests.release.test_catalog_plan import git, snapshot, write
from tests.release.test_catalog_plan import inputs as inputs


@pytest.fixture
def workspace(inputs):
    root = inputs / "platform"
    root.mkdir()
    git(root, "init", "-q")
    write(root, "bom.yaml", (inputs / "bom.yaml").read_text())
    write(root, "gradle.properties", "nanofaasPluginVersion=0.1.9\n")
    snapshot(root)
    return inputs


def assemble(root, flavor="jvm", arch="arm64"):
    return CliRunner().invoke(
        app,
        [
            "release",
            "assemble",
            "--platform-root",
            str(root / "platform"),
            "--nanofaas-root",
            str(root / "java"),
            "--functions-root",
            str(root / "functions"),
            "--sdks-root",
            str(root / "sdks"),
            "--architecture",
            arch,
            "--flavor",
            flavor,
            "--output",
            str(root / "result"),
        ],
    )


def test_refuse_blocked_native_group_before_docker(workspace):
    result = assemble(workspace, "native")
    assert result.exit_code == 2, result.exception
    assert "host builder" in result.output
    assert not (workspace / "result").exists()


def test_never_reuse_existing_output(workspace):
    write(workspace, "result/receipt.json", "old receipt")
    result = assemble(workspace)
    assert result.exit_code == 2
    assert "already exists" in result.output
    assert (workspace / "result/receipt.json").read_text() == "old receipt"


def test_reject_dirty_platform(workspace):
    write(workspace, "platform/bom.yaml", "changed")
    result = assemble(workspace)
    assert result.exit_code == 2
    assert "clean platform" in result.output


@pytest.mark.parametrize(
    ("flavor", "count"), [("default", 33), ("jvm", 9), ("native", 12)]
)
def test_assemble_only_requested_group(workspace, monkeypatch, flavor, count):
    from nanolab.release import catalog_assembly as build

    pin = json.loads((workspace / "bom.yaml").read_text())["sources"]["sdks"]["rev"]
    if flavor == "native":
        bom = json.loads((workspace / "bom.yaml").read_text())
        bom["pluginVersion"] = "0.1.10"
        for role in ("java", "functions", "platform"):
            root = workspace / role
            properties = root / "gradle.properties"
            properties.write_text(properties.read_text().replace("0.1.9", "0.1.10"))
            git(root, "add", "gradle.properties")
            if role == "platform":
                write(root, "bom.yaml", bom)
                git(root, "add", "bom.yaml")
            git(root, "commit", "-qm", "upgrade plugin")
            if role != "platform":
                bom["sources"][role]["rev"] = git(root, "rev-parse", "HEAD")
    calls = []
    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")

    def docker(*args):
        calls.append(args)
        if args[0] == "info":
            return "linux|aarch64"
        if args[:2] == ("image", "ls"):
            return ""
        if args[0] == "build":
            context = Path(args[-1])
            assert (context / "Dockerfile").exists()
            assert git(context, "rev-parse", "HEAD") == pin
            Path(args[args.index("--iidfile") + 1]).write_text(
                image_id(args[args.index("-t") + 1])
            )
            return ""
        assert args[:2] == ("image", "inspect")
        return "linux|arm64|" + image_id(args[-1])

    def gradle(platform, argv, env):
        assert argv[:2] == ("./gradlew", "assembleRecipe")
        assert "publishRecipe" not in argv
        assert env["ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision"] == pin
        sdk = Path(env["ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir"])
        assert git(sdk, "rev-parse", "HEAD") == pin
        assert not (sdk / "ignored").exists()
        assert platform != workspace / "platform"
        assert git(platform, "rev-parse", "HEAD") == git(
            workspace / "platform", "rev-parse", "HEAD"
        )
        opts = dict(arg[2:].split("=", 1) for arg in argv if arg.startswith("-P"))
        recipe = Path(opts["recipe"])
        assert yaml.safe_load(recipe.read_text())["name"] == f"release-arm64-{flavor}"
        write_report(platform, recipe, Path(opts["recipeOutput"]))

    monkeypatch.setattr(build, "_docker", docker)
    monkeypatch.setattr(build, "_gradle", gradle)
    write(workspace, "sdks/ignored", "uncommitted")
    result = assemble(workspace, flavor)
    assert result.exit_code == 0, (result.output, result.exception)
    receipt = json.loads((workspace / "result/receipt.json").read_text())
    assert len(receipt["images"]) == count
    assert receipt["architecture"] == "arm64"
    assert receipt["flavor"] == flavor
    assert sum(a[0] == "build" for a in calls) == int(flavor == "default")
    assert len([a for a in calls if a[:2] == ("image", "inspect")]) == count
    assert all("push" not in a for a in calls)


def image_id(ref):
    return "sha256:" + hashlib.sha256(ref.encode()).hexdigest()


def write_report(platform, recipe, output):
    data = yaml.safe_load(recipe.read_text())
    pins = json.loads((platform / "bom.yaml").read_text())["sources"]

    def source(role):
        pin = pins[role]
        return {
            "version": pin["version"],
            "origin": pin["git"],
            "revision": pin["rev"],
            "dirty": False,
            "local": False,
        }

    tag = data["registry"]["tag"]
    control = data["controlPlane"]
    rows = []
    items = [("control-plane", dict(control, name="control-plane", sdk="java"))]
    for kind in ("function", "service"):
        items.extend((kind, item) for item in data.get(kind + "s", []))
    for kind, item in items:
        server = kind == "control-plane"
        name, sdk = item["name"], item["sdk"]
        mode = item.get("build", {}).get("mode", "container")
        row = {
            "kind": kind,
            "name": name,
            "sdk": sdk,
            "mode": mode,
            "source": source("java" if server else "functions"),
            "image": None,
            "files": [],
            "artifact": None,
        }
        if server:
            row.update(
                variant=item["build"]["variant"],
                optimization="3" if mode == "native" else "c2",
            )
        else:
            row["sdkSource"] = source("sdks")
        if "container" in item:
            ref = (
                data["registry"]["repository"]
                + "/"
                + item["container"]["image"]
                + ":"
                + tag
            )
            row["image"] = {"reference": ref, "id": image_id(ref), "status": "built"}
        if mode == "native":
            lite = sdk == "java-lite"
            row["native"] = {
                "distribution": "community" if lite else "oracle",
                "gc": "serial" if lite else "G1",
                "builder": "container",
                "monitoring": [] if lite else ["jfr"],
                "optimization": "3",
            }
        if mode in {"jvm", "native"}:
            prefix = "control-plane/" if server else f"{kind}s/{sdk}/{name}/"
            row["artifact"] = prefix
            path = prefix + ("application" if mode == "native" else "app.jar")
            write(output, path, "sample")
            row["files"] = [
                {"path": path, "sha256": hashlib.sha256(b"sample").hexdigest()}
            ]
        rows.append(row)
    report = {
        "schemaVersion": 2,
        "recipe": {
            "schemaVersion": 3,
            "name": data["name"],
            "sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
        },
        "source": {"revision": git(platform, "rev-parse", "HEAD"), "dirty": False},
        "tag": tag,
        "modules": control["modules"],
        "components": rows,
    }
    write(output, "distribution.json", report)
    return report


def test_reject_wrong_daemon_and_occupied_tags(monkeypatch):
    from nanolab.release import catalog_assembly as build

    monkeypatch.setattr(build.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(build, "_docker", lambda *_args: "linux|arm64")
    with pytest.raises(ValueError, match="native amd64"):
        build._preflight("amd64", {"demo:one"})
    monkeypatch.setattr(
        build,
        "_docker",
        lambda *args: "linux|amd64" if args[0] == "info" else "demo:one",
    )
    with pytest.raises(ValueError, match="overwrite"):
        build._preflight("amd64", {"demo:one"})


@pytest.mark.parametrize(
    "error",
    [
        "commit",
        "image",
        "digest",
        "service",
        "recipe",
        "artifact",
        "mode",
        "missing",
        "symlink",
    ],
)
def test_failed_checks_leave_no_receipt(workspace, monkeypatch, error):
    from nanolab.release import catalog_assembly as build

    def gradle(platform, argv, env):
        opts = dict(arg[2:].split("=", 1) for arg in argv if arg.startswith("-P"))
        recipe = Path(opts["recipe"])
        output = Path(opts["recipeOutput"])
        data = write_report(platform, recipe, output)
        rows = data["components"]
        file = rows[0]["files"][0]
        if error == "commit":
            rows[0]["source"]["revision"] = "f" * 40
        elif error == "digest":
            file["sha256"] = "0" * 64
        elif error == "service":
            rows[-1]["sdkSource"]["dirty"] = True
        elif error == "recipe":
            recipe.write_text("changed")
        elif error == "artifact":
            rows[0]["artifact"] = "../"
        elif error == "missing":
            rows.pop()
        elif error == "symlink":
            path = output / file["path"]
            path.rename(output / "other")
            path.symlink_to(output / "other")
        elif error == "mode":
            path = output / file["path"]
            path.rename(path.with_name("application"))
            file["path"] = "control-plane/application"
        write(output, "distribution.json", data)

    def docker(*args):
        if args[0] == "info":
            return "linux|arm64"
        if args[1] == "ls":
            return ""
        assert args[1] == "inspect"
        return "linux|arm64|" + image_id("stale" if error == "image" else args[-1])

    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(build, "_docker", docker)
    monkeypatch.setattr(build, "_gradle", gradle)
    result = assemble(workspace)
    assert result.exit_code == 2, (result.output, result.exception)
    assert (workspace / "result/assembly/distribution.json").exists()
    assert not (workspace / "result/receipt.json").exists()
