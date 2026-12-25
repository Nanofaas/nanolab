from __future__ import annotations

import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import cast, override

import pytest
from sonata_engine import Resource, Task, TaskInputs, TaskOutcome, Workflow
from sonata_tasks.vm.ports import VmCommandProvider

from nanolab.tasks.recipes.remote import (
    RemoteRecipeRun,
    bundle_recipe_source,
    remote_recipe_distribution_resource,
    remote_recipe_root,
    remote_recipe_run_resource,
    with_network_plugins,
)
from nanolab.tasks.resource_tasks import acquire_now, resource_of
from nanolab.tasks.vm.models import VmRequest
from nanolab.workspace.paths import bundled_assets_root
from nanolab.workspace.recipe import RecipeRun, prepare_recipe_run
from tests.tasks.recipes.test_workflow import _report, _write_recipe


def test_remote_bundle_retains_source_but_removes_git_remote_and_hooks(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    (source / ".git" / "hooks").mkdir(parents=True)
    (source / ".git" / "objects" / "info").mkdir(parents=True)
    (source / ".git" / "config").write_text(
        '[remote "origin"]\n url = https://secret.example/token\n'
    )
    (source / ".git" / "hooks" / "post-checkout").write_text("secret hook")
    (source / ".git" / "objects" / "info" / "alternates").write_text(
        "/host/private/repo"
    )
    (source / "hello.txt").write_text("tracked edit")
    archive = tmp_path / "source.tar.gz"

    bundle_recipe_source(source, archive)

    with tarfile.open(archive, "r:gz") as bundle:
        names = bundle.getnames()
        assert "source/hello.txt" in names
        assert "source/.git/hooks/post-checkout" not in names
        assert "source/.git/objects/info/alternates" not in names
        config = bundle.extractfile("source/.git/config")
        assert config is not None
        assert b"secret.example" not in config.read()


def test_remote_bundle_preserves_tracked_diff_and_executable_mode(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source with spaces"
    source.mkdir()

    def git(root: Path, *args: str) -> bytes:
        return subprocess.check_output(("git", *args), cwd=root)

    git(source, "init", "-q")
    git(source, "config", "user.email", "test@example.com")
    git(source, "config", "user.name", "Test")
    (source / "old.txt").write_text("remove me")
    (source / "script.sh").write_text("exit 0\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "initial")
    (source / "old.txt").unlink()
    (source / "script.sh").write_text("exit 1\n")
    (source / "script.sh").chmod(0o755)
    recipe = tmp_path / "profile.yaml"
    recipe.write_text("schemaVersion: 3\n")
    staged = prepare_recipe_run(source, recipe, tmp_path / "run", "recipe-123")
    archive = tmp_path / "source.tar.gz"

    bundle_recipe_source(staged.source_dir, archive)
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    with tarfile.open(archive, "r:gz") as bundle:
        bundle.extractall(extracted, filter="data")
    remote = extracted / "source"

    assert git(remote, "rev-parse", "HEAD") == git(source, "rev-parse", "HEAD")
    assert git(remote, "diff", "HEAD", "--binary") == git(
        source, "diff", "HEAD", "--binary"
    )
    assert not (remote / "old.txt").exists()
    assert (remote / "script.sh").stat().st_mode & 0o111


def test_failed_vm_gradle_fetches_log_and_rejects_stale_report(tmp_path: Path) -> None:
    local = RecipeRun(
        tmp_path / "source",
        tmp_path / "recipe.yaml",
        tmp_path / "distribution",
        "recipe-123abc",
    )
    local.output_dir.mkdir()
    (local.output_dir / "distribution.json").write_text('{"stale":true}')
    remote = RemoteRecipeRun(local, PurePosixPath("/home/ubuntu/nanolab-recipe-123abc"))
    resource = resource_of(
        "remote run",
        lambda _inputs: remote,
        lambda _inputs, _value: None,
    )

    class Provider:
        def __init__(self) -> None:
            self.fetched: list[str] = []

        def exec_argv(self, _request, argv, **_kwargs):
            return SimpleNamespace(
                return_code=1 if argv[0] == "sh" else 0,
                stdout="failed",
                stderr="build error",
            )

        def transfer_from(self, _request, *, source, destination):
            self.fetched.append(source)
            destination.write_text("remote log")
            return SimpleNamespace(return_code=0)

    provider = Provider()
    distribution = remote_recipe_distribution_resource(
        run=resource,
        provider=cast(VmCommandProvider, provider),
        request=VmRequest(lifecycle="multipass", name="test"),
        functions=(),
        required_modules=frozenset(),
    )
    inputs = TaskInputs._for_resources({resource: remote}, {resource})

    with pytest.raises(RuntimeError, match="VM command failed"):
        acquire_now(distribution, inputs)
    assert str(remote.root / "gradle.log") in provider.fetched
    assert (local.output_dir.parent / "gradle.log").read_text() == "remote log"


class _LocalVm:
    """A VM whose filesystem is a local directory: its commands really run."""

    def __init__(self, failing: str | None = None) -> None:
        self.failing = failing

    def exec_argv(self, _request, argv, *, remote_dir=None, **_kwargs):
        done = subprocess.run(argv, cwd=remote_dir, capture_output=True, text=True)
        failed = argv[0] == self.failing
        return SimpleNamespace(
            return_code=1 if failed else done.returncode,
            stdout=done.stdout,
            stderr="interrupted" if failed else done.stderr,
        )

    def transfer_to(self, _request, *, source, destination):
        shutil.copyfile(source, destination)
        return SimpleNamespace(return_code=0)

    def transfer_from(self, _request, *, source, destination):
        if not Path(source).is_file():
            return SimpleNamespace(return_code=1, stderr="No such file")
        shutil.copyfile(source, destination)
        return SimpleNamespace(return_code=0)


def _staged(
    tmp_path: Path, vm: _LocalVm, evidence: tuple[tuple[str, Path], ...] = ()
) -> tuple[Resource[RemoteRecipeRun], PurePosixPath, Resource[RecipeRun]]:
    source = tmp_path / "source"
    source.mkdir()
    for argv in (
        ("init", "-q"),
        ("config", "user.email", "test@example.com"),
        ("config", "user.name", "Test"),
    ):
        subprocess.run(("git", *argv), cwd=source, check=True)
    (source / "tracked").write_text("one")
    subprocess.run(("git", "add", "."), cwd=source, check=True)
    subprocess.run(("git", "commit", "-qm", "initial"), cwd=source, check=True)
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\n")
    local = prepare_recipe_run(source, recipe, tmp_path / "run/recipe", "recipe-abc1")
    run = resource_of("local", lambda _inputs: local, lambda _inputs, _value: None)
    request = VmRequest(lifecycle="multipass", name="test", home=str(tmp_path / "vm"))
    (tmp_path / "vm").mkdir()
    stage = remote_recipe_run_resource(
        run=run,
        provider=cast(VmCommandProvider, vm),
        request=request,
        run_dir=tmp_path / "run/recipe",
        tag="recipe-abc1",
        evidence=evidence,
    )
    return stage, remote_recipe_root(request, "recipe-abc1"), run


def test_a_retry_replaces_what_an_earlier_stage_left(tmp_path: Path) -> None:
    """Reproduced: extraction over an earlier stage kept its extra files."""
    stage, root, run = _staged(tmp_path, _LocalVm())
    Path(root, "source").mkdir(parents=True)
    Path(root, "source/stray").write_text("from an earlier stage")

    _ = acquire_now(
        stage,
        TaskInputs._for_resources({run: acquire_now(run, TaskInputs.empty())}, {run}),
    )

    assert Path(root, "source/tracked").read_text() == "one"
    assert not Path(root, "source/stray").exists()


def test_an_interrupted_extraction_publishes_no_stage(tmp_path: Path) -> None:
    stage, root, run = _staged(tmp_path, _LocalVm(failing="tar"))

    with pytest.raises(RuntimeError, match="interrupted"):
        acquire_now(
            stage,
            TaskInputs._for_resources(
                {run: acquire_now(run, TaskInputs.empty())}, {run}
            ),
        )

    assert not Path(root, "source").exists()


@pytest.mark.parametrize(
    ("failure", "keep", "evidence"),
    [
        (None, False, True),
        ("test failed", False, True),
        ("test failed before k6", False, False),
        ("test failed", True, True),
    ],
)
def test_the_stage_owns_its_evidence_and_its_cleanup(
    tmp_path: Path, failure: str | None, keep: bool, evidence: bool
) -> None:
    """Evidence is fetched on failure too, and the stage survives only `--keep`."""
    local = tmp_path / "k8s-queue-burst.json"
    stage, root, _run = _staged(
        tmp_path, _LocalVm(), evidence=(("k8s-queue-burst.json", local),)
    )

    class Validate(Task[None]):
        title = "Validate"

        @override
        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            remote = inputs.resource(stage)
            if evidence:
                Path(remote.root, "k8s-queue-burst.json").write_text("{}")
            if failure:
                raise RuntimeError(failure)
            return TaskOutcome(value=None)

    workflow = Workflow("validate")
    workflow.keep = keep
    workflow.add(Validate(), requires=(stage,))
    if failure:
        with pytest.raises(RuntimeError, match=failure) as raised:
            workflow.run()
        assert "Cleanup errors" not in str(raised.value)
    else:
        workflow.run()

    assert local.is_file() is evidence
    assert Path(root).exists() is keep


def test_a_vm_report_must_name_the_source_its_run_staged(tmp_path: Path) -> None:
    recipe = tmp_path / "recipe.yaml"
    _write_recipe(recipe)
    local = RecipeRun(
        tmp_path / "source", recipe, tmp_path / "distribution", "recipe-123abc"
    )
    local.output_dir.mkdir()
    # The report names revision 123; this run staged 456.
    (tmp_path / "recipe-inputs.json").write_text(
        json.dumps({"revision": "456", "patchSha256": "edits"})
    )
    report = _report(recipe, local.tag, "published")
    remote = RemoteRecipeRun(local, PurePosixPath("/home/ubuntu/nanolab-recipe-123abc"))
    resource = resource_of(
        "remote run", lambda _inputs: remote, lambda _inputs, _value: None
    )

    class Provider:
        def exec_argv(self, _request, _argv, **_kwargs):
            return SimpleNamespace(return_code=0, stdout="", stderr="")

        def transfer_from(self, _request, *, source, destination):
            destination.write_text(
                json.dumps(report) if source.endswith(".json") else "log"
            )
            return SimpleNamespace(return_code=0)

    distribution = remote_recipe_distribution_resource(
        run=resource,
        provider=cast(VmCommandProvider, Provider()),
        request=VmRequest(lifecycle="multipass", name="test"),
        functions=(),
        required_modules=frozenset(),
    )

    with pytest.raises(ValueError, match="source differs"):
        acquire_now(
            distribution, TaskInputs._for_resources({resource: remote}, {resource})
        )


def _helm_report(root: Path, mode: str, published: bool):
    import hashlib

    import yaml

    from nanolab.workspace.paths import discover_tool_root

    recipe = discover_tool_root() / f"recipes/validate-k8s-{mode}.yaml"
    profile = yaml.safe_load(recipe.read_text())
    control = profile["controlPlane"]
    modules = control["modules"]
    report = _report(recipe, "001", "published" if published else "built")
    report["modules"] = modules
    component = report["components"][0]
    component["mode"] = mode
    image = component["image"]
    image["id"] = "sha256:" + "b" * 64
    if published:
        image["digest"] = "sha256:" + "c" * 64
    for kind in ("function", "service"):
        entry = profile[kind + "s"][0]
        report["components"].append(
            {
                "kind": kind,
                "sdk": entry["sdk"],
                "name": entry["name"],
                "mode": entry["build"]["mode"],
                "image": {
                    **image,
                    "reference": image["reference"].replace(
                        "control-plane", entry["container"]["image"]
                    ),
                },
            }
        )
    if mode != "rust":
        component["variant"] = control["build"]["variant"]
        component["optimization"] = "3" if mode == "native" else "c2"
        return recipe, report

    artifact = root / "distribution/control-plane"
    artifact.mkdir(parents=True)
    binary = artifact / "nanofaas-control-plane"
    binary.write_bytes(b"fixture")
    revision = "a" * 40
    metadata = {
        "sourceCommit": revision,
        "profile": "release",
        "target": "aarch64-unknown-linux-gnu",
        "binarySha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "lockfileSha256": "f" * 64,
    }
    manifest = artifact / "artifact-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                **metadata,
                "schemaVersion": 1,
                "requestedModules": modules,
                "effectiveModules": modules,
                "moduleSources": [
                    {
                        "id": name,
                        "origin": "official",
                        "version": "1",
                        "revision": revision,
                    }
                    for name in modules
                ],
            }
        )
    )
    component.pop("variant")
    component.pop("optimization")
    component.update(
        sdk="rust",
        source={"revision": revision, "dirty": False},
        artifact="control-plane/",
        rust={**metadata, "manifest": "control-plane/artifact-manifest.json"},
        files=[
            {
                "path": "control-plane/" + file.name,
                "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            }
            for file in (binary, manifest)
        ],
    )
    return recipe, report


@pytest.mark.nanofaas
@pytest.mark.parametrize(
    ("mode", "published", "error"),
    [
        *(
            (mode, published, None)
            for mode in ("jvm", "native", "rust")
            for published in (False, True)
        ),
        ("rust", False, "module"),
        ("rust", True, "digest"),
        ("rust", False, "profile"),
    ],
)
def test_recipe_helm_inputs(tmp_path, monkeypatch, mode, published, error):
    import os

    import yaml
    from sonata_tasks.execution.models import TaskResult

    from nanolab.tasks.components.helm import control_plane_helm_values, helm_set_args
    from nanolab.tasks.platform import (
        PlatformFunction,
        PlatformRequest,
        _helm_release_with_endpoint,
    )
    from nanolab.tasks.recipes.workflow import (
        RecipeBinding,
        assembled_recipe_distribution_resource,
    )
    from tests.tasks.recipes.test_validation import (
        RecordingExecutor,
        acquire_in_workflow,
    )
    from tests.tasks.recipes.test_workflow import _Executor

    platform = Path(
        os.environ.get("NANOFAAS_PLATFORM_ROOT", os.environ["NANOFAAS_ROOT"])
    )
    script = "scripts/helm_values.py"
    if not (platform / script).exists():
        pytest.skip("Historical platform without distribution Helm values")
    node = tmp_path / "vm" if published else tmp_path
    recipe, report = _helm_report(node, mode, published)
    if error == "profile":
        report["components"][0]["rust"]["profile"] = "dev"
    run = RecipeRun(tmp_path / "source", recipe, tmp_path / "distribution", "001")
    (tmp_path / "recipe-inputs.json").write_text(
        json.dumps({"revision": "123", "patchSha256": "edits"})
    )
    for root in {node, tmp_path}:
        (root / "source/scripts").mkdir(parents=True)
        shutil.copyfile(platform / script, root / "source" / script)
    role = "stack" if published else "host"
    release_report = node / "distribution/distribution.json"
    required = frozenset({"k8s-deployment-provider", "build-metadata", "sync-queue"})
    if error == "module":
        required |= {"async-queue"}
    functions = (("word-stats", "java"),)
    services = (("warm-echo", "java"),)
    if published:
        remote = RemoteRecipeRun(run, node)
        staged = resource_of("VM", lambda _: remote, lambda *_: None)

        def publish(*args, **kwargs):
            release_report.write_text(json.dumps(report))

        monkeypatch.setattr("nanolab.tasks.recipes.remote.run_remote_logged", publish)
        distribution = remote_recipe_distribution_resource(
            run=staged,
            provider=cast(VmCommandProvider, _LocalVm()),
            request=VmRequest(lifecycle="multipass", name="test"),
            functions=functions,
            services=services,
            required_modules=required,
        )
    else:
        staged = resource_of("Local", lambda _: run, lambda *_: None)
        distribution = assembled_recipe_distribution_resource(
            run=staged,
            executor=_Executor(release_report, report),
            functions=functions,
            services=services,
            required_modules=required,
        )

    class Executor(RecordingExecutor):
        def run(self, task, *, dry_run=False):
            self.specs.append(task)
            assert task.role == role
            if task.argv[0] == "python3":
                assert str(node / "source" / script) in task.argv
                assert str(release_report) in task.argv
                if error == "digest":
                    release_report.write_text(release_report.read_text() + " ")
                done = subprocess.run(task.argv, text=True, capture_output=True)
                if done.returncode:
                    raise RuntimeError(done.stderr)
            return TaskResult(
                task_id="", status="passed", return_code=0, stdout="10.1.2.3"
            )

    values = control_plane_helm_values(
        namespace="verify",
        control_plane_image=None,
        image_pull_policy="IfNotPresent",
        sync_queue_admission_enabled=True,
    )
    executor = Executor()
    request = PlatformRequest(
        backend="k8s",
        functions=(PlatformFunction("fn", "image", "{}", ("true",)),),
        recipe=RecipeBinding(distribution, {}, tmp_path),
        execution_role=role,
        namespace="verify",
        helm_chart=str(platform / "deploy/helm/nanofaas"),
        helm_values=helm_set_args(values),
    )
    release = _helm_release_with_endpoint(request, executor, tmp_path, ())
    if error:
        messages = {
            "module": "required control-plane modules",
            "digest": "does not match",
            "profile": "Rust profile differs",
        }
        with pytest.raises((ValueError, RuntimeError), match=messages[error]):
            acquire_in_workflow(release)
        assert not any(task.argv[0] == "helm" for task in executor.specs)
        return
    assert acquire_in_workflow(release) == "http://10.1.2.3:8080"
    assert [task.argv[0] for task in executor.specs] == [
        "python3",
        "helm",
        "kubectl",
        "helm",
    ]
    args = executor.specs[1].argv
    assert not any(
        v.startswith(("controlPlane.image.repository=", "controlPlane.image.tag="))
        for v in args
    )
    path = Path(args[args.index("-f") + 1])
    assert path.parent == node
    assert set(json.loads(path.read_text())["controlPlane"]["modules"]) == required
    if published:
        assert list(run.output_dir.iterdir()) == [run.output_dir / "distribution.json"]
    rendered = subprocess.check_output(
        (
            "helm",
            "template",
            "test",
            request.helm_chart,
            "--show-only",
            "templates/control-plane-deployment.yaml",
            *args[args.index("-f") :],
        ),
        text=True,
    )
    container = yaml.safe_load(rendered)["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == report["components"][0]["image"]["reference"]
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert [p["containerPort"] for p in container["ports"]] == [8080, 8081]
    env = {entry["name"]: entry.get("value") for entry in container["env"]}
    if mode == "rust":
        assert "JAVA_TOOL_OPTIONS" not in env
        assert "--listen" in container["args"]
        assert env["SYNCQUEUE_ADMISSIONENABLED"] == "true"
        assert env["NANOFAAS_K8S_IMAGEPULLPOLICY"] == "IfNotPresent"
        assert not env.keys() & {
            "NANOFAAS_DEPLOYMENT_DEFAULTBACKEND",
            "NANOFAAS_DEPLOYMENT_DEFAULT_BACKEND",
            "NANOFAAS_K8S_CALLBACKURL",
            "NANOFAAS_K8S_CALLBACK_URL",
        }
    else:
        assert env["JAVA_TOOL_OPTIONS"] in container["args"]
        assert env["SYNC_QUEUE_ADMISSION_ENABLED"] == "true"
        assert env["NANOFAAS_DEPLOYMENT_DEFAULT_BACKEND"] == "k8s"
        assert env["NANOFAAS_K8S_CALLBACK_URL"].startswith(
            "http://control-plane.verify."
        )


def test_the_containerd_build_finds_the_network_plugins_of_the_machine() -> None:
    """The server's own tests start it, and it refuses a missing directory."""
    installed = re.search(
        r"NANOFAAS_CONTAINERD_CNIPLUGINDIRECTORY=([^\\]+)",
        (bundled_assets_root() / "containerd-rootless/session.sh").read_text(),
    )
    assert installed is not None

    assert with_network_plugins(("./gradlew", "publishRecipe")) == (
        "env",
        f"NANOFAAS_CONTAINERD_CNIPLUGINDIRECTORY={installed[1]}",
        "./gradlew",
        "publishRecipe",
    )


@pytest.mark.parametrize("mode", ["jvm", "rust"])
def test_a_fresh_machine_fetches_what_the_rust_checks_read_offline(
    tmp_path: Path, mode: str
) -> None:
    """The platform README asks for both fetches before the first Rust build."""
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text(f"controlPlane: {{build: {{mode: {mode}}}}}\n")
    local = RecipeRun(tmp_path, recipe, tmp_path / "distribution", "recipe-123abc")
    local.output_dir.mkdir()
    remote = RemoteRecipeRun(local, PurePosixPath("/home/ubuntu/nanolab-recipe-123abc"))
    resource = resource_of(
        "remote run", lambda _inputs: remote, lambda _inputs, _value: None
    )
    scripts: list[str] = []

    class Provider:
        def exec_argv(self, _request, argv, **_kwargs):
            if argv[0] == "sh":
                scripts.append(argv[2])
            return SimpleNamespace(
                return_code=int(argv[0] == "sh"), stdout="", stderr=""
            )

        def transfer_from(self, _request, **_kwargs):
            return SimpleNamespace(return_code=1, stderr="absent", stdout="")

    distribution = remote_recipe_distribution_resource(
        run=resource,
        provider=cast(VmCommandProvider, Provider()),
        request=VmRequest(lifecycle="multipass", name="test"),
        functions=(),
        required_modules=frozenset(),
        platform_sources={"rust": {"git": "https://example.org/rust", "rev": "d" * 40}},
    )
    with pytest.raises(RuntimeError, match="VM command failed"):
        acquire_now(
            distribution, TaskInputs._for_resources({resource: remote}, {resource})
        )

    before = scripts[0].split("publishRecipe")[0]
    checkout = f"{remote.root}/rust"
    expected = [
        f"git clone --quiet --no-checkout https://example.org/rust {checkout}",
        f"git -C {checkout} checkout --quiet --detach {'d' * 40}",
        f"cargo fetch --locked --manifest-path {checkout}/Cargo.toml",
        "cargo fetch --locked --manifest-path "
        f"{checkout}/tools/architecture/Cargo.toml",
    ]
    assert [line in before for line in expected] == [mode == "rust"] * 4
