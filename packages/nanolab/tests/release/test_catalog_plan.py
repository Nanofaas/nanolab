"""Offline release plans use committed sources even when Java bundles no functions."""

import hashlib
import json
import subprocess

import pytest
import yaml
from typer.testing import CliRunner

from nanolab.app.main import app
from nanolab.workspace.paths import discover_tool_root


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def git(root, *args):
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def snapshot(root):
    git(root, "add", ".")
    git(root, "commit", "-qm", "snapshot")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def inputs(tmp_path):
    java, functions, sdks = (tmp_path / name for name in ("java", "functions", "sdks"))
    for root in (java, functions, sdks):
        root.mkdir()
        git(root, "init", "-q")
    write(java, "build.gradle", "version = '0.24.0'\n")
    write(java, "gradle.properties", "nanofaasGradlePluginVersion=0.1.9\n")
    write(functions, "gradle.properties", "nanofaasPluginVersion=0.1.9\n")
    write(java, "platform/control-plane/app/build.gradle", "")
    write(java, "platform/control-plane/app/Dockerfile", "")
    write(sdks, "runtimes/watchdog/Dockerfile", "")
    versions = {"java": "0.24.0", "functions": "0.1.0", "sdks": "0.24.1"}
    sources = {
        key: {"git": f"https://example.org/{key}", "version": version}
        for key, version in versions.items()
    }
    catalog = {
        "schemaVersion": 1,
        "version": "0.1.0",
        "sdkRange": "[0.24.0,0.25.0)",
        "entries": {},
    }
    profiles = discover_tool_root() / "recipes"
    items = {}
    for mode in ("jvm", "native", "default"):
        profile = yaml.safe_load((profiles / f"release-amd64-{mode}.yaml").read_text())
        profile.update(schemaVersion=3, name=f"release-{mode}")
        profile["registry"]["tag"] = "local"
        if mode == "default":
            profile["services"][0]["sdkEntry"] = "bash"
        write(
            tmp_path,
            f"recipes/release/{mode}.yaml",
            "# original bytes\n" + yaml.safe_dump(profile),
        )
        for module in profile["controlPlane"]["modules"]:
            write(
                java,
                f"platform/modules/{module}/module.properties",
                f"id={module}\ndefaultEnabled=true\n",
            )
        for item in profile["functions"]:
            items[item["name"], item["sdk"]] = "function"
    items["warm-echo", "java"] = "service"
    entries = {}
    for _, sdk in items:
        path = "runtimes/watchdog" if sdk == "bash" else f"sdks/{sdk}"
        entries[sdk] = {"path": path}
        write(sdks, path + "/sdk.yaml", {"id": sdk, "schemaVersion": 1})
    write(
        sdks,
        "catalog.yaml",
        {"schemaVersion": 1, "version": "0.24.1", "entries": entries},
    )
    sources["sdks"]["rev"] = snapshot(sdks)
    for (name, sdk), kind in items.items():
        path = f"functions/{name}" if kind == "function" else "services/java/warm-echo"
        catalog["entries"][name] = {"kind": kind, "path": path}
        write(functions, path + "/function.yaml", {"schemaVersion": 1, "name": name})
        project = path + "/" + sdk if kind == "function" else path
        manifest = {
            "name": name + "-" + sdk,
            "sdkSource": sources["sdks"],
            "catalog": {"family": name, "runtime": "exec" if sdk == "bash" else sdk},
            "x-cli": {"build": {"context": ".", "dockerfile": "Dockerfile"}},
        }
        if name.startswith("one-shot-") and name != "one-shot-workload":
            manifest.update(
                buildFrom="one-shot-workload", env={"FUNCTION_HANDLER": name}
            )
            manifest["x-cli"]["build"]["context"] = "../../one-shot-workload/rust"
        else:
            write(functions, project + "/Dockerfile", "")
        write(functions, project + "/deploy.yaml", manifest)
    write(functions, "catalog.yaml", catalog)
    git(
        functions,
        "update-index",
        "--add",
        "--cacheinfo",
        f"160000,{sources['sdks']['rev']},.nanofaas/sdk",
    )
    # Keep the gitlink staged even without a working copy of the SDK.
    git(functions, "add", "catalog.yaml", "functions", "services", "gradle.properties")
    git(functions, "commit", "-qm", "catalog")
    sources["functions"]["rev"] = git(functions, "rev-parse", "HEAD")
    sources["java"]["rev"] = snapshot(java)
    write(
        tmp_path,
        "bom.yaml",
        {
            "schemaVersion": 1,
            "pluginVersion": "0.1.9",
            "version": "0.1.0",
            "sources": sources,
        },
    )
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "recipes", "bom.yaml")
    git(tmp_path, "commit", "-qm", "static profiles")
    return tmp_path


def invoke(root):
    git(root, "add", "bom.yaml")
    git(root, "commit", "--allow-empty", "-qm", "set BOM")
    return CliRunner().invoke(
        app,
        [
            "release",
            "plan",
            "--bom",
            str(root / "bom.yaml"),
            "--nanofaas-root",
            str(root / "java"),
            "--functions-root",
            str(root / "functions"),
            "--sdks-root",
            str(root / "sdks"),
        ],
    )


def test_dual_arch_plan_uses_bom_commits_and_independent_versions(inputs):
    write(inputs / "java", "build.gradle", "invalid dirty version")
    write(inputs / "functions", "catalog.yaml", "broken")
    write(inputs / "sdks", "catalog.yaml", "broken")
    result = invoke(inputs)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["sources"] == json.loads((inputs / "bom.yaml").read_text())["sources"]
    assert (inputs / "functions/catalog.yaml").read_text() == "broken"
    assert data["scope"] == "inventory"
    assert data["pluginVersion"] == "0.1.9"
    for arch in ("amd64", "arm64"):
        groups = data["architectures"][arch]
        assert {k: len(v["images"]) for k, v in groups.items()} == {
            "jvm": 9,
            "native": 12,
            "default": 33,
        }
        assert data["platformCommit"] == git(inputs, "rev-parse", "HEAD")
        assert groups["native"]["tag"] == f"v0.24.0-{arch}-native"
        for flavor, group in groups.items():
            path = inputs / "recipes/release" / f"{flavor}.yaml"
            assert group["recipe"] == yaml.safe_load(path.read_bytes())
            assert (
                group["profileSha256"]
                == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            )
        assert groups["default"]["recipe"]["schemaVersion"] == 3
        assert (
            groups["native"]["recipe"]["functions"][0]["build"]["builder"]
            == "container"
        )
        blocked = groups["native"]["blockedImages"]
        assert len(blocked) == 11
        assert {"java-warm-echo", "java-word-stats", "java-lite-word-stats"} <= set(
            blocked
        )
        assert "control-plane" not in blocked
        assert groups["jvm"]["blockedImages"] == []
        assert groups["default"]["recipe"]["services"][0]["sdkEntry"] == "bash"
        images = groups["default"]["images"]
        assert images["watchdog"]["owner"] == "sdks"
        assert (
            images["rust-one-shot-sort"]["context"]
            == "functions/one-shot-workload/rust"
        )
        assert groups["jvm"]["images"]["java-warm-echo"]["owner"] == "functions"


@pytest.mark.parametrize("change", ["swap", "builder", "watchdog", "uncommitted"])
def test_static_recipe_drift_is_rejected(inputs, change):
    flavor = "default" if change == "watchdog" else "native"
    path = inputs / "recipes/release" / f"{flavor}.yaml"
    data = yaml.safe_load(path.read_bytes())
    if change == "swap":
        one, two = data["functions"][:2]
        one["container"], two["container"] = two["container"], one["container"]
    elif change == "builder":
        data["functions"][0]["build"]["builder"] = "host"
    elif change == "watchdog":
        data["services"][0]["sdkEntry"] = "rust"
    path.write_text(yaml.safe_dump(data))
    if change != "uncommitted":
        git(inputs, "add", "recipes")
    result = invoke(inputs)
    assert result.exit_code == 2, result.output[:300]


@pytest.mark.parametrize("drift", [None, "java", "functions"])
def test_container_builder_requires_consistent_plugin_pins(inputs, drift):
    bom = json.loads((inputs / "bom.yaml").read_text())
    bom["pluginVersion"] = "0.1.10"
    for role in ("java", "functions"):
        if role == drift:
            continue
        root = inputs / role
        properties = root / "gradle.properties"
        original = properties.read_text()
        properties.write_text(original.replace("0.1.9", "0.1.10"))
        git(root, "add", "gradle.properties")
        git(root, "commit", "-qm", "upgrade plugin")
        bom["sources"][role]["rev"] = git(root, "rev-parse", "HEAD")
        properties.write_text(original)  # Only the committed value matters.
    write(inputs, "bom.yaml", bom)
    result = invoke(inputs)
    if drift:
        assert result.exit_code == 2, result.output[:300]
        assert f"{drift} plugin version" in result.output
        return
    assert result.exit_code == 0, result.output[:300]
    data = json.loads(result.stdout)
    for arch in ("amd64", "arm64"):
        native = data["architectures"][arch]["native"]
        assert len(native["images"]) == 12
        assert native["blockedImages"] == []
        assert native["blockReason"] is None
        for key in ("functions", "services"):
            assert all(
                x["build"]["builder"] == "container" for x in native["recipe"][key]
            )


@pytest.mark.parametrize(
    "properties",
    [
        "nanofaasPluginVersion=0.1.9\nnanofaasPluginVersion:0.1.10",
        "nanofaasPluginVersion=0.1.9\nnanofaasPluginVersion 0.1.10",
        "nanofaasPluginVersion=0.1.9 ",
        "another=value\\\nnanofaasPluginVersion=0.1.9",
        "nanofaasPluginVersion=0.1.9\nnanofaasPluginVersi\\u006fn=0.1.10",
    ],
)
def test_reject_ambiguous_gradle_plugin_pins(inputs, properties):
    bom = json.loads((inputs / "bom.yaml").read_text())
    root = inputs / "functions"
    write(root, "gradle.properties", properties + "\n")
    git(root, "add", "gradle.properties")
    git(root, "commit", "-qm", "ambiguous plugin pin")
    bom["sources"]["functions"]["rev"] = git(root, "rev-parse", "HEAD")
    write(inputs, "bom.yaml", bom)
    result = invoke(inputs)
    assert result.exit_code == 2, result.output[:300]
    assert "functions plugin version" in result.output


@pytest.mark.parametrize(
    "problem",
    [
        "version",
        "bad-revision",
        "tree",
        "plugin",
        "pre-v3",
        "missing-function",
        "pin",
        "range",
        "gitlink",
        "watchdog",
    ],
)
def test_reject_incomplete_or_inconsistent_release_inputs(inputs, problem):
    bom = json.loads((inputs / "bom.yaml").read_text())
    functions = inputs / "functions"
    if problem == "version":
        bom["sources"]["functions"]["version"] = "0.24.0"
    elif problem == "bad-revision":
        bom["sources"]["java"]["rev"] = "HEAD"
    elif problem == "tree":
        bom["sources"]["java"]["rev"] = git(inputs / "java", "rev-parse", "HEAD^{tree}")
    elif problem == "plugin":
        del bom["pluginVersion"]
    elif problem == "pre-v3":
        bom["pluginVersion"] = "0.1.8"
    elif problem == "watchdog":
        (inputs / "sdks/runtimes/watchdog/Dockerfile").unlink()
        bom["sources"]["sdks"]["rev"] = snapshot(inputs / "sdks")
    else:
        if problem == "gitlink":
            git(
                functions,
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{'a' * 40},.nanofaas/sdk",
            )
        elif problem == "pin":
            path = functions / "functions/word-stats/java/deploy.yaml"
            path.write_text(path.read_text().replace("0.24.1", "0.23.1"))
        else:
            catalog = json.loads((functions / "catalog.yaml").read_text())
            if problem == "range":
                catalog["sdkRange"] = "[0.24.0,0.24.1)"
            else:
                del catalog["entries"]["word-stats"]
            write(functions, "catalog.yaml", catalog)
        git(functions, "add", "catalog.yaml", "functions")
        git(functions, "commit", "-qm", "drift")
        bom["sources"]["functions"]["rev"] = git(functions, "rev-parse", "HEAD")
    write(inputs, "bom.yaml", bom)
    result = invoke(inputs)
    assert result.exit_code == 2, result.output[:300]
    assert "Invalid value" in result.output
    if problem == "pre-v3":
        assert "schema v3" in result.output
    if problem == "watchdog":
        assert "watchdog" in result.output
    assert "architectures" not in result.stdout
