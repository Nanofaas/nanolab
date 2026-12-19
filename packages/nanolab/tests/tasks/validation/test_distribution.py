"""The local CLI contract must reject broken distributions before execution."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from nanolab.tasks.recipes.workflow import read_distribution

MODULES = ["runtime-config", "container-deployment-provider"]


def fixture(root: Path, role="java"):
    profile = f"cli-contract-{role}"
    base = root / profile
    base.mkdir()
    recipe = root / "recipes" / (profile + ".yaml")
    recipe.parent.mkdir(exist_ok=True)
    mode = "jvm" if role == "java" else "rust"
    recipe.write_text(
        yaml.safe_dump(
            {
                "name": profile,
                "schemaVersion": 3,
                "controlPlane": {"build": {"mode": mode}, "modules": MODULES},
                "cli": {"build": {"mode": mode}},
                "functions": [
                    {
                        "name": "word-stats",
                        "sdk": "java",
                        "build": {"mode": "jvm"},
                        "container": {"image": "word-stats-java"},
                    }
                ],
            }
        )
    )
    pins = {
        key: {"rev": char * 40, "git": f"https://example.org/{key}", "version": "1.0"}
        for key, char in zip(["java", "rust", "functions", "sdks"], "abcd", strict=True)
    }
    (root / "bom.yaml").write_text(yaml.safe_dump({"sources": pins}))

    def source(key):
        value = pins[key]
        return {
            "origin": value["git"],
            "revision": value["rev"],
            "version": value["version"],
            "dirty": False,
        }

    def component(kind, name, filename):
        path = base / filename
        path.parent.mkdir(exist_ok=True)
        if path.suffix == ".zip":
            with ZipFile(path, "w") as archive:
                archive.writestr("nanofaas-cli-1.0/bin/nanofaas-cli", "launcher")
                archive.writestr("nanofaas-cli-1.0/lib/cli.jar", "library")
        else:
            path.write_bytes(b"fixture")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result = {
            "kind": kind,
            "name": name,
            "sdk": role,
            "mode": mode,
            "source": source(role),
            "artifact": filename if kind == "cli" and role == "java" else kind + "/",
            "image": None,
            "files": [{"path": filename, "sha256": digest}],
        }
        if role == "rust":
            result["rust"] = {
                "target": "aarch64-unknown-linux-gnu",
                "binarySha256": digest,
                "sourceCommit": pins[role]["rev"],
            }
            manifest = path.parent / "artifact-manifest.json"
            result["rust"]["manifest"] = str(manifest.relative_to(base))
            manifest.write_text(
                json.dumps(
                    {
                        **result["rust"],
                        "schemaVersion": 1,
                        "effectiveModules"
                        if kind == "control-plane"
                        else "modules": MODULES,
                    }
                )
            )
            result["files"].append(
                {
                    "path": result["rust"]["manifest"],
                    "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                }
            )
            path.chmod(0o755)
        return result

    report = base / "distribution.json"
    components = [
        component(
            "control-plane",
            "control-plane",
            "control-plane/"
            + ("app.jar" if role == "java" else "nanofaas-control-plane"),
        ),
        component(
            "cli",
            "nanofaas-cli",
            "cli/" + ("nanofaas-cli-1.0.zip" if role == "java" else "nanofaas"),
        ),
        {
            "kind": "function",
            "name": "word-stats",
            "sdk": "java",
            "mode": "jvm",
            "source": source("functions"),
            "sdkSource": source("sdks"),
            "image": {
                "reference": f"nanofaas/{profile}/word-stats-java:local",
                "id": "sha256:" + "f" * 64,
                "status": "built",
            },
        },
    ]
    report.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "tag": "local",
                "modules": MODULES,
                "recipe": {
                    "sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
                    "name": profile,
                    "schemaVersion": 3,
                },
                "source": {"revision": "e" * 40, "dirty": False},
                "components": components,
            }
        )
    )
    return report, recipe


def test_cli_zip(tmp_path):
    report, recipe = fixture(tmp_path)
    with pytest.raises(ValueError, match="image"):
        read_distribution(report, recipe=recipe, tag="local", published=False)
    dist = read_distribution(
        report, recipe=recipe, tag="local", published=False, allow_files=True
    )
    assert dist.control_plane().image is None
    assert dist.components[1].files[0].path.endswith(".zip")
    data = json.loads(report.read_text())
    data["components"][2]["image"] = None
    report.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="image"):
        read_distribution(
            report, recipe=recipe, tag="local", published=False, allow_files=True
        )


@pytest.mark.parametrize(
    "damage",
    ["hash", "escape", "symlink", "module", "target", "source", "tag", "manifest"],
)
def test_before_spawn(tmp_path, damage):
    from nanolab.tasks.distribution import load_profile

    report, _ = fixture(tmp_path, "rust")
    data = json.loads(report.read_text())
    server = data["components"][0]
    if damage == "hash":
        server["files"][0]["sha256"] = "a" * 64
    elif damage == "escape":
        server["files"][0]["path"] = "../outside"
    elif damage == "symlink":
        binary = report.parent / server["files"][0]["path"]
        binary.rename(tmp_path / "outside")
        binary.symlink_to(tmp_path / "outside")
    elif damage == "module":
        data["modules"] = []
    elif damage == "target":
        server["rust"]["target"] = "x86_64-unknown-linux-gnu"
    elif damage == "manifest":
        server["rust"]["manifest"] = "control-plane/undeclared.json"
    elif damage == "source":
        server["source"]["revision"] = "0" * 40
    else:
        data["tag"] = "stale"
    report.write_text(json.dumps(data))
    with pytest.raises(
        ValueError, match=r"checksum|distribution|modules|Rust|source|tag|manifest"
    ):
        load_profile(tmp_path, report, "rust", target="aarch64-unknown-linux-gnu")


def test_roles(tmp_path):
    from nanolab.tasks.distribution import select_inputs

    java, _ = fixture(tmp_path)
    rust, _ = fixture(tmp_path, "rust")
    picked = select_inputs(tmp_path, rust, java, target="aarch64-unknown-linux-gnu")
    assert picked.primary.control_plane().sdk == "rust"
    assert picked.client.control_plane().sdk == "java"
    assert picked.image == "sha256:" + "f" * 64
    assert (
        picked.cli_sha
        == json.loads(java.read_text())["components"][1]["files"][0]["sha256"]
    )
    data = json.loads(java.read_text())
    data["components"][2]["image"]["id"] = "sha256:" + "0" * 64
    java.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="image"):
        select_inputs(tmp_path, rust, java, target="aarch64-unknown-linux-gnu")


def test_lifecycle(tmp_path):
    from sonata_engine import TaskInputs

    from nanolab.tasks.distribution import select_inputs, stage_inputs
    from nanolab.tasks.resource_tasks import acquire_now, release_now

    report, _ = fixture(tmp_path)
    picked = select_inputs(tmp_path, report, None, target="aarch64-unknown-linux-gnu")
    work = tmp_path / "work"
    stage = stage_inputs(picked, work, inspect_image=lambda image: image)
    inputs = TaskInputs._for_resources({}, set())
    owned = acquire_now(stage, inputs)
    assert (work / "cli/bin/nanofaas-cli").read_text() == "launcher"
    assert (work / "control-plane/app.jar").read_bytes() == b"fixture"
    release_now(stage, inputs, owned)
    assert not work.exists()
    assert report.is_file()
    (report.parent / "control-plane/app.jar").write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        acquire_now(stage, inputs)
    assert not work.exists()


def test_distribution_plan(tmp_path, monkeypatch):
    from nanolab.application.execution import build_role_bindings
    from nanolab.application.inputs import load_environment, load_scenario
    from nanolab.plans.cli import build_cli_plan
    from nanolab.workspace.paths import discover_tool_root

    config = load_scenario(
        discover_tool_root() / "scenarios/cli-contract-container.yaml"
    )
    env = load_environment(None)
    bindings, _ = build_role_bindings(env)
    report, _ = fixture(tmp_path)
    monkeypatch.setattr(
        "nanolab.plans.cli_distribution.tracked_state", lambda path: ("0" * 40, b"")
    )
    with pytest.raises(ValueError, match="platform revision"):
        build_cli_plan(config, bindings, repo_root=tmp_path, distribution=report)
    monkeypatch.setattr(
        "nanolab.plans.cli_distribution.tracked_state", lambda path: ("e" * 40, b"")
    )
    workflow = build_cli_plan(
        config,
        bindings,
        repo_root=tmp_path,
        distribution=report,
        environment=env,
        run_dir=tmp_path / "run",
    )
    tasks = [task.task_id for task in workflow.compile().tasks]
    assert any("verified-cli-distribution" in name for name in tasks)
    assert any("invoke-word-stats-java" in name for name in tasks)
    assert not any(
        "build-" in name or "registry" in name or "push-" in name for name in tasks
    )
    assert not (tmp_path / "run").exists()
    with pytest.raises(ValueError, match="requires --distribution"):
        build_cli_plan(config, bindings, repo_root=tmp_path, cli_distribution=report)


@pytest.mark.parametrize("command", ["plan", "run"])
def test_reference_needs_main_report(tmp_path, command):
    from typer.testing import CliRunner

    from nanolab.app.main import app

    report, _ = fixture(tmp_path)
    result = CliRunner().invoke(
        app, [command, "cli-contract-container.yaml", "--cli-distribution", str(report)]
    )
    assert result.exit_code == 2
    assert "requires" in result.output and "distribution" in result.output


def test_plan_with_only_trusted_profile_files(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from nanolab.app.main import app

    report, _ = fixture(tmp_path)
    (tmp_path / "platform-revision").write_text("e" * 40 + "\n")
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)
    monkeypatch.setattr(
        "nanolab.plans.cli_distribution.tracked_state",
        lambda *_: pytest.fail("A profile snapshot must not require Git"),
    )
    result = CliRunner().invoke(
        app,
        [
            "plan",
            "cli-contract-container.yaml",
            "--profile-root",
            str(tmp_path),
            "--distribution",
            str(report),
        ],
    )
    assert result.exit_code == 0, (result.exception, result.output)
    assert "invoke-word-stats-java" in result.output
    assert "build-" not in result.output


@pytest.mark.parametrize("command", ["plan", "run"])
@pytest.mark.parametrize("revision", ["wrong", "d" * 40])
def test_prebuilt_rejects_untrusted_revision_before_start(tmp_path, command, revision):
    from typer.testing import CliRunner

    from nanolab.app.main import app

    report, _ = fixture(tmp_path)
    (tmp_path / "platform-revision").write_text(revision)
    result = CliRunner().invoke(
        app,
        [
            command,
            "cli-contract-container.yaml",
            "--profile-root",
            str(tmp_path),
            "--distribution",
            str(report),
            "--run-dir",
            str(tmp_path / "results"),
        ],
    )
    assert result.exit_code == 2, (result.exception, result.output)
    assert "revision" in result.output
    assert not (tmp_path / "results").exists()


def test_missing_image_rejected_before_staging(tmp_path):
    from sonata_engine import TaskInputs

    from nanolab.tasks.distribution import select_inputs, stage_inputs
    from nanolab.tasks.resource_tasks import acquire_now

    report, _ = fixture(tmp_path)
    picked = select_inputs(tmp_path, report, None, target="aarch64-unknown-linux-gnu")
    work = tmp_path / "work"

    def missing(image):
        assert not work.exists()
        return "missing"

    with pytest.raises(ValueError, match="image"):
        acquire_now(
            stage_inputs(picked, work, inspect_image=missing),
            TaskInputs._for_resources({}, set()),
        )
    assert not work.exists()


def test_run_records_export_revision_without_git(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from nanolab.app.main import app

    report, _ = fixture(tmp_path)
    (tmp_path / "platform-revision").write_text("e" * 40)
    monkeypatch.delenv("NANOFAAS_ROOT", raising=False)
    monkeypatch.setattr(
        "nanolab.runner.git_provenance", lambda *_: pytest.fail("No Git for an export")
    )
    monkeypatch.setattr("nanolab.runner._run_selected_workflow", lambda *a, **kw: None)
    out = tmp_path / "results"
    result = CliRunner().invoke(
        app,
        [
            "run",
            "cli-contract-container.yaml",
            "--profile-root",
            str(tmp_path),
            "--distribution",
            str(report),
            "--run-dir",
            str(out),
        ],
    )
    assert result.exit_code == 0, (result.exception, result.output)
    metadata = json.loads((out / "run-metadata.json").read_text())
    assert metadata["git_commit"] == "e" * 40
    assert metadata["git_dirty"] is None
