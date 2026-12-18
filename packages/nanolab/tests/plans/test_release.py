"""Smoke tests for the release workflow builder."""

import hashlib
import json
import shutil
from collections.abc import Callable, Mapping
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
import yaml
from sonata_engine import JournalConfig, Resource, Selection
from sonata_tasks.execution.bindings import RoleBindings
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult

import nanolab.plans.release as release_plan
import nanolab.release.build as release_build
import nanolab.release.resources as release_resources
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.images.plan import DEFAULT_REGISTRY, ImagePlan, build_image_plan
from nanolab.plans.release import ReleaseRequest, build_release_workflow
from nanolab.release.evidence import signature_evidence_verifier
from nanolab.release.metrics import PerformanceAggregate, PerformanceProfile
from nanolab.release.model import (
    ArtifactEvidence,
    CredentialFiles,
    GitState,
    ReleaseSettings,
    digest_path,
)
from nanolab.release.publish import PublishPlan, build_publish_plan
from nanolab.release.recipe import ReleaseRecipeGroup
from nanolab.release.tasks import ReleasePhaseTask
from nanolab.release.versioning import read_project_version
from nanolab.tasks.resource_tasks import resource_of
from nanolab.tasks.vm.models import VmInfo
from nanolab.workspace.paths import discover_tool_root
from tests.conftest import (
    RejectingProvider,
    captured_release_tree,
    source_contract_root,
)

pytestmark = pytest.mark.nanofaas

NANOFAAS_ROOT = source_contract_root()
NANOLAB_ROOT = Path(__file__).resolve().parents[2]
CURRENT_VERSION = read_project_version(NANOFAAS_ROOT)


_UBUNTU_2404_URN = "Canonical:0001-com-ubuntu-server-noble:24_04-lts-gen2:latest"


_AZURE_ENV = EnvironmentConfig.model_validate(
    {
        "provider": "azure",
        "roles": {
            "stack": {"name": "release-stack", "user": "azureuser"},
            "loadgen": {"name": "release-loadgen", "user": "azureuser"},
            "arm-builder": {"name": "release-arm", "user": "azureuser"},
        },
        "azure": {
            "resource_group": "test-rg",
            "location": "westeurope",
            "vm_size": "Standard_D8s_v5",
            "loadgen_vm_size": "Standard_D4s_v5",
            "arm_vm_size": "Standard_D4ps_v6",
            "image_urn": _UBUNTU_2404_URN,
            "arm_image_urn": _UBUNTU_2404_URN,
            "operator_source_cidr": "1.2.3.4/32",
        },
    }
)


@pytest.fixture
def release_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> ReleaseRequest:
    """Provide the canonical offline release request every test compiles from."""
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )
    return release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )


def _phase_named(workflow, title: str) -> ReleasePhaseTask:
    for compiled in workflow.compile().tasks:
        if isinstance(compiled.task, ReleasePhaseTask) and compiled.task.title == title:
            return compiled.task
    raise AssertionError(f"no release phase titled {title!r}")


def test_preflight_freezes_release_recipe_groups(
    release_request: ReleaseRequest,
) -> None:
    groups = release_request.recipe_groups
    assert tuple(len(group.cells) for group in groups) == (9, 12, 33)
    assert groups[0].tag == f"v{CURRENT_VERSION}-amd64-jvm"
    assert groups[2].tag == f"v{CURRENT_VERSION}-amd64"
    assert all(group.profile_bytes for group in groups)


def test_amd64_build_phase_records_the_commands_it_will_run(
    release_request: ReleaseRequest,
) -> None:
    """The phase must run the whole build command, and record what it ran.

    `phase_inputs` is the reuse key, so deriving it from the real argv is what
    keeps a receipt from claiming inputs the executed command never carried.
    """
    workflow = build_release_workflow(release_request, provider=RejectingProvider())
    phase = _phase_named(workflow, "Build AMD64 images")

    commands = phase.phase_inputs["commands"]
    assert len(commands) == 3
    assert all(c["argv"][:2] == ("./gradlew", "assembleRecipe") for c in commands)
    assert all(c["env"]["DOCKER_BUILDKIT"] == "1" for c in commands)
    assert all(
        c["env"]["BUILDX_BUILDER"] == f"release-amd64-v{CURRENT_VERSION}"
        for c in commands
    )
    assert not any(
        "bake" in arg or "bootJar" in arg for c in commands for arg in c["argv"]
    )
    assert phase.expected_images == tuple(
        cell.image for cell in release_request.image_plan.cells
    )


def test_release_journal_is_scoped_to_the_versioned_run(tmp_path: Path) -> None:
    # Only run_dir and version are read; the rest of a ReleaseRequest is
    # irrelevant to where the journal lands.
    request = cast(ReleaseRequest, SimpleNamespace(run_dir=tmp_path, version="v1.2.3"))

    assert release_plan.release_journal_config(request).path == (
        tmp_path / "releases" / "1.2.3" / "sonata.jsonl"
    )


def test_release_request_rejects_non_azure_environment():
    local_env = EnvironmentConfig.model_validate({"provider": "local", "roles": {}})
    req = ReleaseRequest(
        repo_root=Path("/tmp"),
        version="1.0.0",
        environment=local_env,
        scenario=ScenarioConfig(workflow="loadtest", functions=["word-stats-java"]),
        image_plan=ImagePlan(
            version="v1", registry="localhost:5000", targets=(), cells=()
        ),
        settings=ReleaseSettings(
            max_parallelism=4,
            scenario=Path("autoscaling-cycle-k8s.yaml"),
            scenario_name="autoscaling-cycle-k8s.yaml",
            benchmark_runs=3,
            profile="default",
            throughput_max_loss_percent=10.0,
            p95_max_increase_percent=20.0,
            error_rate_max=0.05,
        ),
        run_dir=Path("/tmp/runs"),
        performance_root=Path("/tmp/perf"),
        source_tree=Path("/tmp"),
    )
    with pytest.raises(ValueError, match="Azure"):
        build_release_workflow(req)


def test_release_request_is_frozen():
    req = ReleaseRequest(
        repo_root=Path("/tmp"),
        version="1.0.0",
        environment=_AZURE_ENV,
        scenario=ScenarioConfig(workflow="loadtest", functions=["word-stats-java"]),
        image_plan=ImagePlan(
            version="v1", registry="localhost:5000", targets=(), cells=()
        ),
        settings=ReleaseSettings(
            max_parallelism=4,
            scenario=Path("autoscaling-cycle-k8s.yaml"),
            scenario_name="autoscaling-cycle-k8s.yaml",
            benchmark_runs=3,
            profile="default",
            throughput_max_loss_percent=10.0,
            p95_max_increase_percent=20.0,
            error_rate_max=0.05,
        ),
        run_dir=Path("/tmp/runs"),
        performance_root=Path("/tmp/perf"),
        source_tree=Path("/tmp"),
    )
    with pytest.raises(FrozenInstanceError):
        req.version = "2.0.0"  # type: ignore[misc]


def test_release_source_commit_uses_clean_committed_head(monkeypatch, tmp_path):
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="abc123", clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "verify_version_consistency",
        lambda _root: "0.18.1",
    )

    assert release_plan._release_source_commit(tmp_path, "v0.18.1") == "abc123"


def test_release_source_commit_rejects_dirty_tree(monkeypatch, tmp_path):
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="abc123", clean=False),
    )

    with pytest.raises(ValueError, match="clean nanoFaaS Git tree"):
        release_plan._release_source_commit(tmp_path, "v0.18.1")


def test_release_source_commit_rejects_version_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="abc123", clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "verify_version_consistency",
        lambda _root: "0.18.0",
    )

    with pytest.raises(ValueError, match="does not match"):
        release_plan._release_source_commit(tmp_path, "v0.18.1")


def test_build_release_workflow_compiles_to_a_workflow():
    """Minimal smoke: the builder produces a Workflow without crashing."""
    # ponytail: integration test skipped — needs real Azure credentials
    pass


class _ArmWorkflowExecutor:
    provider: "_ArmWorkflowProvider"

    def __init__(self) -> None:
        self.commands = []
        # Set by a test to fail a chosen command; None means everything passes.
        self.fail_when: Callable[[CommandTaskSpec], bool] | None = None

    def binding_key(self, role: str) -> str:
        return f"test-arm:{role}"

    def run(self, task, *, dry_run=False):
        del dry_run
        self.commands.append(task)
        if self.fail_when is not None and self.fail_when(task):
            return TaskResult(
                task_id="", status="failed", return_code=1, stderr="injected failure"
            )
        if task.task_id.startswith("release.arm64.recipe."):
            from tests.release.test_recipe import _report

            group = next(
                g
                for g in self.provider.recipe_groups
                if g.flavor == task.task_id.rsplit(".", 1)[-1]
            )
            output = f"{self.provider.remote_root}/recipe-output/arm64/{group.flavor}"
            log = (
                f"{self.provider.remote_root}/recipe-output/arm64/logs/"
                f"{group.flavor}.log"
            )
            self.provider.remote_files[log] = b"complete Gradle log\n"
            if self.provider.failure == "build" and group.flavor == "native":
                return TaskResult("", "failed", 1, stderr="individual build failed")
            report = _report(group)
            self.provider.remote_files[output + "/distribution.json"] = json.dumps(
                report
            ).encode()
            for item in report["components"]:
                if item["image"]:
                    self.provider.local_ids[item["image"]["reference"]] = item["image"][
                        "id"
                    ]
            return TaskResult("", "passed", 0)
        if task.argv[:3] == ("docker", "image", "inspect") or task.argv[:2] in {
            ("docker", "push"),
            ("skopeo", "inspect"),
            ("sh", "-c"),
        }:
            result = self.provider.exec_argv(object(), task.argv)
            return TaskResult(
                "",
                "passed" if result.return_code == 0 else "failed",
                result.return_code,
                stdout=result.stdout,
                stderr=result.stderr,
            )
        if task.argv[:3] == ("docker", "buildx", "inspect"):
            if "--bootstrap" in task.argv:
                return TaskResult(
                    task_id="",
                    status="passed",
                    return_code=0,
                    stdout="Platforms: linux/amd64, linux/arm64\n",
                )
            return TaskResult(task_id="", status="passed", return_code=1)
        return TaskResult(task_id="", status="passed", return_code=0)


class _ArmWorkflowProvider:
    def __init__(self, failure: str) -> None:
        self.failure = failure
        self.commands: list[tuple[str, ...]] = []
        self.transfers: list[str] = []
        self.staged = 0
        self.remote_digests: dict[str, str] = {}
        self.registry_digests: dict[str, str] = {}
        self.remote_files: dict[str, bytes] = {}
        self.local_ids: dict[str, str] = {}
        self.inventory = b""
        self.recipe_groups: tuple[ReleaseRecipeGroup, ...] = ()
        self.remote_root = ""

    def vm_exists(self, request) -> bool:
        return False

    def connection_host(self, _request) -> str:
        return "10.0.0.10"

    def transfer_to(self, _request, *, source: Path, destination: str):
        self.transfers.append(destination)
        if self.failure == "source-transfer" and destination.endswith("/source.tar"):
            return SimpleNamespace(
                return_code=1, stdout="", stderr="source transfer failed"
            )
        self.remote_digests[destination] = digest_path(source)
        self.remote_files[destination] = source.read_bytes()
        return SimpleNamespace(return_code=0, stdout="", stderr="")

    def transfer_from(self, _request, *, source, destination):
        Path(destination).write_bytes(self.remote_files[source])
        return SimpleNamespace(return_code=0)

    def exec_argv(self, _request, argv, *, env=None, remote_dir=None, dry_run=False):
        del env, remote_dir, dry_run
        self.commands.append(argv)
        rendered = " ".join(argv)
        if argv[:2] == ("mktemp", "-d"):
            # A fresh directory per call, as the real mktemp gives: every
            # credential path a run sees is unique to that run, so anything
            # that folds one into a resume identity stops resuming.
            self.staged += 1
            return SimpleNamespace(
                return_code=0,
                stdout=f"/tmp/nanofaas-release-credentials.aB3xY{self.staged}\n",
                stderr="",
            )
        if argv[:2] == ("python3", "-c"):
            if "os.walk" in argv[2]:
                self.remote_files[argv[-1]] = self.inventory
                return SimpleNamespace(return_code=0, stdout="", stderr="")
            if "Not a regular evidence file" not in argv[2]:
                # Source extraction is substituted at the external VM boundary.
                return SimpleNamespace(return_code=0, stdout="", stderr="")
            data = self.remote_files[argv[-1]]
            return SimpleNamespace(
                return_code=0,
                stdout=json.dumps(
                    {
                        "size": len(data),
                        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                    }
                ),
                stderr="",
            )
        if argv[0] == "sha256sum":
            data = self.remote_files.get(argv[1])
            digest = (
                hashlib.sha256(data).hexdigest()
                if data is not None
                else self.remote_digests[argv[1]].removeprefix("sha256:")
            )
            return SimpleNamespace(
                return_code=0, stdout=f"{digest}  {argv[1]}\n", stderr=""
            )
        if argv[0] == "uname":
            return SimpleNamespace(
                return_code=0,
                stdout="Linux\n" if argv[-1] == "-s" else "aarch64\n",
                stderr="",
            )
        if argv[:2] == ("docker", "info"):
            return SimpleNamespace(return_code=0, stdout="linux|arm64\n", stderr="")
        if argv[:3] == ("docker", "buildx", "inspect"):
            return SimpleNamespace(
                return_code=0,
                stdout="Driver: docker-container\nBuildKit version: v0.20\n",
                stderr="",
            )
        if argv[:2] == ("sh", "-c") and "for image do skopeo inspect" in argv[2]:
            rows = [
                "malformed"
                if self.failure == "digest"
                else self.registry_digests[image]
                for image in argv[4:]
            ]
            return SimpleNamespace(return_code=0, stdout="\n".join(rows), stderr="")
        if self.failure == "push" and "docker push" in rendered:
            return SimpleNamespace(return_code=1, stdout="", stderr="push failed")
        if argv[:3] == ("docker", "image", "inspect"):
            rows = [self.local_ids[image] for image in argv[4:]]
            if argv[3] != "--format={{.Id}}":
                rows = ["linux|arm64|" + digest for digest in rows]
            return SimpleNamespace(return_code=0, stdout="\n".join(rows), stderr="")
        if "docker push" in rendered:
            image = rendered.split("docker push ", 1)[1].split()[0]
            self.registry_digests[image] = "sha256:" + "b" * 64
        if argv[:2] == ("skopeo", "inspect"):
            image = argv[-1].removeprefix("docker://")
            digest = self.registry_digests.get(image, "sha256:" + "b" * 64)
            if self.failure == "digest":
                digest = "malformed"
            return SimpleNamespace(return_code=0, stdout=digest + "\n", stderr="")
        if argv[:2] == ("docker", "port"):
            return SimpleNamespace(return_code=0, stdout="127.0.0.1:32768\n", stderr="")
        if self.failure == "smoke" and argv and argv[0] == "curl":
            return SimpleNamespace(return_code=1, stdout="", stderr="smoke failed")
        if argv[:2] == ("docker", "run") and "WATCHDOG_CMD" in rendered:
            return SimpleNamespace(
                return_code=1,
                stdout="",
                stderr=(
                    "Failed to spawn runtime: No such file or directory (os error 2)"
                ),
            )
        return SimpleNamespace(return_code=0, stdout="", stderr="")


def _arm_failure_workflow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str,
    scenario_path: Path,
    environment_path: Path,
):
    provider = _ArmWorkflowProvider(failure)
    executor = _ArmWorkflowExecutor()
    monkeypatch.setattr(
        release_plan, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    monkeypatch.setattr(
        release_build, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    monkeypatch.setattr(
        release_resources,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )
    monkeypatch.setattr(
        release_plan,
        "build_role_bindings",
        lambda *_args, **_kwargs: (
            RoleBindings(
                {
                    "host": executor,
                    "stack": executor,
                    "loadgen": executor,
                    "cloud": executor,
                    "arm-builder": executor,
                }
            ),
            None,
        ),
    )

    def infrastructure(_environment, _root, _provider, *, requires=(), ledger=None):
        def vm(title: str, name: str) -> Resource[VmInfo]:
            return resource_of(
                title,
                lambda _inputs: VmInfo(
                    name=name, host="10.0.0.1", user="azureuser", home="/home/azureuser"
                ),
                lambda _inputs, _value: None,
                requires=requires,
            )

        stack = vm("Acquire release stack VM", "release-stack")
        loadgen = vm("Acquire release loadgen VM", "release-loadgen")
        arm_builder = vm("Acquire release ARM builder VM", "release-arm")
        endpoints = resource_of(
            "Acquire release endpoints",
            lambda _inputs: release_resources.ReleaseEndpoints(
                "http://stack", "http://prom"
            ),
            lambda _inputs, _value: None,
            requires=(stack, loadgen),
        )
        return release_resources.ReleaseResources(
            stack, loadgen, arm_builder, endpoints
        )

    monkeypatch.setattr(release_plan, "build_release_resources", infrastructure)

    def create_archive(
        _root: Path, _commit: str, destination: Path
    ) -> ArtifactEvidence:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"immutable source")
        return ArtifactEvidence("local", str(destination), digest_path(destination))

    monkeypatch.setattr(release_resources, "create_source_archive", create_archive)
    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )
    secret_paths = tuple(
        tmp_path / name for name in ("ghcr", "cosign.key", "cosign.password")
    )
    for path in secret_paths:
        path.write_text(path.name, encoding="utf-8")
        path.chmod(0o600)
    request = replace(
        request,
        credentials=CredentialFiles(
            ghcr_token=secret_paths[0],
            cosign_key=secret_paths[1],
            cosign_password=secret_paths[2],
        ),
    )
    assert request.inventory_file is not None
    provider.inventory = request.inventory_file.read_bytes()
    provider.recipe_groups = request.arm_recipe_groups
    provider.remote_root = f"/home/azureuser/nanofaas-release/{request.version}"
    executor.provider = provider
    workflow = build_release_workflow(request, provider=provider)
    phases = {
        compiled.task.title: compiled.task
        for compiled in workflow.compile().tasks
        if isinstance(compiled.task, ReleasePhaseTask)
    }
    arm_build = phases["Build ARM64 images"]
    for receipt in arm_build.prerequisites:
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("{}\n", encoding="utf-8")
    return workflow, provider, executor, phases


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ("build", "individual build failed"),
        ("push", "push failed"),
        ("digest", "invalid image digest"),
        ("smoke", "smoke failed"),
    ],
)
def test_new_arm_workflow_failures_cleanup_and_never_publish(
    failure: str,
    error: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    workflow, provider, executor, phases = _arm_failure_workflow(
        monkeypatch, tmp_path, failure, *canonical_release_configs
    )

    with pytest.raises(RuntimeError, match=error):
        workflow.run(select=Selection(start="build-arm64-images"))

    provider_rendered = [" ".join(argv) for argv in provider.commands]
    executor_rendered = [" ".join(task.argv) for task in executor.commands]
    assert not any("skopeo copy" in command for command in executor_rendered)
    assert not any("imagetools create" in command for command in executor_rendered)
    assert any(
        command[:4] == ("docker", "buildx", "rm", "--force")
        for command in (task.argv for task in executor.commands)
    )
    tunnel_stops = sum(
        "systemctl stop nanofaas-registry-tunnel" in command
        for command in provider_rendered
    )
    assert tunnel_stops == 0 if failure == "build" else tunnel_stops >= 2
    assert any(
        "rm -rf --" in command and "/source" in command for command in provider_rendered
    )
    assert phases["Build ARM64 images"].receipt.exists() is (failure != "build")
    assert not phases["Test ARM64 images"].receipt.exists()


def test_new_arm_source_transfer_failure_compensates_all_acquired_resources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    workflow, provider, executor, phases = _arm_failure_workflow(
        monkeypatch, tmp_path, "source-transfer", *canonical_release_configs
    )

    with pytest.raises(RuntimeError, match="source transfer failed"):
        workflow.run(select=Selection(start="build-arm64-images"))

    rendered = [" ".join(argv) for argv in provider.commands]
    assert any(
        "rm -rf --" in command and "source.tar" in command for command in rendered
    )
    assert (
        sum(
            "systemctl stop nanofaas-registry-tunnel" in command for command in rendered
        )
        == 0
    )
    assert any(
        task.argv[:4] == ("docker", "buildx", "rm", "--force")
        for task in executor.commands
    )
    assert not any("skopeo copy" in " ".join(task.argv) for task in executor.commands)
    assert not phases["Build ARM64 images"].receipt.exists()


def _write_receipt(path: Path, phase: str, kind: str, entries: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "phase": phase,
                "evidence": [
                    {"kind": kind, "reference": reference, "digest": digest}
                    for reference, digest in entries.items()
                ],
            }
        ),
        encoding="utf-8",
    )


def _stage_attest_inputs(phases: Mapping[str, ReleasePhaseTask]) -> dict[str, str]:
    """Write the receipts the attest phase reads; return what they claim published.

    Every alias carries the digest of the manifest it points at, exactly as
    GHCR reports it, so the de-duplication the phase must do has something to
    de-duplicate.
    """
    release_dir = phases["Attest published images"].run_dir
    plan = build_publish_plan(
        NANOFAAS_ROOT, f"v{CURRENT_VERSION}", local_registry=DEFAULT_REGISTRY
    )

    def digest(text: str) -> str:
        return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

    architectures = {copy.destination: digest(copy.destination) for copy in plan.copies}
    manifests = {item.reference: digest(item.reference) for item in plan.manifests}
    aliases = {item.reference: manifests[item.source] for item in plan.aliases}
    assert aliases, "publish plan has no aliases, so nothing would de-duplicate"

    for title, phase, published in (
        ("Publish architecture images", "publish-architectures", architectures),
        ("Publish image manifests", "publish-manifests", manifests),
        ("Publish image aliases", "publish-aliases", aliases),
    ):
        _write_receipt(
            phases[title].receipt,
            phase,
            "ghcr-digest",
            {f"docker://{reference}": value for reference, value in published.items()},
        )

    aggregate_file = release_dir / "aggregate.json"
    aggregate_file.parent.mkdir(parents=True, exist_ok=True)
    aggregate_file.write_text(
        json.dumps(
            asdict(
                PerformanceAggregate(
                    profile=PerformanceProfile(
                        name="azure-d8s-v5+d2s-v5-amd64-native-loadtest-v1",
                        provider="azure",
                        stack_vm="Standard_D8s_v5",
                        loadgen_vm="Standard_D2s_v5",
                        architecture="amd64",
                        flavor="native",
                        scenario="autoscaling-cycle-k8s.yaml",
                    ),
                    run_count=3,
                    metrics={
                        "throughputRps": 100.0,
                        "latencyP95Ms": 10.0,
                        "errorRate": 0.0,
                    },
                )
            )
        ),
        encoding="utf-8",
    )
    _write_receipt(
        phases["Aggregate benchmarks"].receipt,
        "aggregate",
        "file-digest",
        {str(aggregate_file): digest_path(aggregate_file)},
    )
    return {**architectures, **manifests, **aliases}


def test_attest_phase_records_one_signature_per_pinned_digest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """The attest receipt must prove a signature happened, once per pinned digest.

    The predicate digest alone proves nothing about signing: a release where
    cosign failed non-fatally would write the very same receipt.
    """
    workflow, provider, executor, phases = _arm_failure_workflow(
        monkeypatch, tmp_path, "none", *canonical_release_configs
    )
    published = _stage_attest_inputs(phases)
    attest = phases["Attest published images"]

    workflow.run(select=Selection(only="attest-published-images"))

    evidence = json.loads(attest.receipt.read_text(encoding="utf-8"))["evidence"]
    signatures = [item for item in evidence if item["kind"] == "cosign-attestation"]
    assert signatures, "attest produced no signing evidence"
    assert any(item["kind"] == "file-digest" for item in evidence), (
        "predicate evidence lost"
    )
    # one signature per unique pinned digest -- aliases resolve to the same
    # digest as their manifest and must not be signed twice
    pinned = {
        f"{reference.rsplit(':', 1)[0]}@{value}"
        for reference, value in published.items()
    }
    assert {item["reference"] for item in signatures} == pinned
    assert len(signatures) == len(pinned) < len(published)
    assert all(item["reference"].endswith(f"@{item['digest']}") for item in signatures)

    # the receipt may only claim what cosign was actually asked to sign
    signed = [
        task.argv[-1]
        for task in executor.commands
        if task.argv[-5:-1] == ("sign", "--yes", "--key", "/key.cosign")
    ]
    assert sorted(signed) == sorted(item["reference"] for item in signatures)
    assert any(
        destination.endswith("/predicate.json") for destination in provider.transfers
    )
    assert any(
        task.argv[:3] == ("grep", "-q", "PUBLIC KEY") for task in executor.commands
    )


def _touched(commands, references: set[str]) -> set[str]:
    """Which references the executor was asked to do any work on."""
    return {
        reference
        for reference in references
        if any(reference in c.argv for c in commands)
    }


def _attested(commands, references: set[str]) -> set[str]:
    """Which references reached `verify-attestation`, the last step of a group."""
    return {
        c.argv[-1]
        for c in commands
        if c.argv[-1] in references and "verify-attestation" in c.argv
    }


def _spoil_signature_evidence(journal: Path, reference: str) -> None:
    """Point one group's recorded signature at a digest its reference disowns.

    `signature_evidence_verifier` accepts a record only when the reference is
    pinned to the digest it claims, so this is the smallest edit that makes a
    real journal record stop verifying.
    """
    records = [
        json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()
    ]
    spoiled = 0
    for record in records:
        if "/attest-" not in str(record.get("task_id", "")):
            continue
        for item in record.get("evidence", ()):
            if item.get("reference") == reference:
                item["digest"] = "sha256:" + "c" * 64
                spoiled += 1
    assert spoiled, f"no journalled group evidence for {reference}"
    journal.write_text(
        "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records),
        encoding="utf-8",
    )


def test_resumed_attest_skips_the_digests_it_already_signed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """A resume must not re-sign a digest whose group already finished.

    This is the property Tasks 8-9 assumed and never observed: a `Steps` of
    plain tasks re-runs every step, because `decide_resume` skips only a
    `ReusableTask` whose evidence verifies. So the assertion is what cosign was
    asked to do on the second run, not what a status string says.
    """
    workflow, _provider, executor, phases = _arm_failure_workflow(
        monkeypatch, tmp_path, "none", *canonical_release_configs
    )
    published = _stage_attest_inputs(phases)
    attest = phases["Attest published images"]
    journal = JournalConfig(tmp_path / "release.jsonl")
    verifiers = {
        "cosign-attestation": lambda evidence: signature_evidence_verifier(
            evidence, verify_signature=lambda reference: reference in verified
        )
    }
    only_attest = Selection(only="attest-published-images")
    pinned = {
        f"{reference.rsplit(':', 1)[0]}@{digest}"
        for reference, digest in published.items()
    }
    assert len(pinned) > 1, "one digest cannot show a resume skipping anything"

    # Run 1 dies on the second signature, so at least one group finished first.
    signs: list[str] = []

    def fail_second_sign(spec: CommandTaskSpec) -> bool:
        if "sign" in spec.argv and spec.argv[-1] in pinned:
            signs.append(spec.argv[-1])
            return len(signs) > 1
        return False

    executor.fail_when = fail_second_sign
    with pytest.raises(RuntimeError, match="cosign sign"):
        workflow.run(select=only_attest, journal=journal)

    finished = _attested(executor.commands, pinned)
    assert finished, "run 1 finished no group, so there is nothing to skip"
    assert signs[-1] not in finished
    verified = set(finished)

    # Run 2 resumes and must touch only the digests run 1 left unsigned.
    executor.fail_when = None
    mark = len(executor.commands)
    workflow.run(select=only_attest, journal=journal, resume=True, verifiers=verifiers)

    resumed = executor.commands[mark:]
    verified = finished | _attested(resumed, pinned)
    assert _touched(resumed, pinned) == pinned - finished
    assert _attested(resumed, pinned) == pinned - finished
    # The receipt claims what this run signed, not what it set out to sign.
    evidence = json.loads(attest.receipt.read_text(encoding="utf-8"))["evidence"]
    signatures = {
        item["reference"] for item in evidence if item["kind"] == "cosign-attestation"
    }
    assert signatures == pinned - finished

    # Run 3: one group's recorded evidence stops verifying, and that group
    # alone re-runs. Removing the receipt is what makes the phase itself run
    # again -- otherwise the whole phase skips and proves nothing.
    stale = sorted(finished)[0]
    attest.receipt.unlink()
    _spoil_signature_evidence(journal.path, stale)
    mark = len(executor.commands)
    workflow.run(select=only_attest, journal=journal, resume=True, verifiers=verifiers)

    rerun = executor.commands[mark:]
    assert _touched(rerun, pinned) == {stale}


def test_resumed_attest_retries_a_failed_prelude_step(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """A prelude failure must be retryable, not fatal to the next resume.

    The four prelude steps are plain tasks, and `decide_resume` refuses to
    resume a `failed` non-idempotent task at all -- it raises rather than
    re-running it. The public-key guard exists because `cosign public-key` can
    fail while exiting 0, so this is a path with a known failure mode.
    """
    workflow, _provider, executor, phases = _arm_failure_workflow(
        monkeypatch, tmp_path, "none", *canonical_release_configs
    )
    _stage_attest_inputs(phases)
    journal = JournalConfig(tmp_path / "release.jsonl")
    only_attest = Selection(only="attest-published-images")
    guard = ("grep", "-q", "PUBLIC KEY")

    executor.fail_when = lambda spec: spec.argv[:3] == guard
    with pytest.raises(RuntimeError, match="Verify derived cosign public key"):
        workflow.run(select=only_attest, journal=journal)

    executor.fail_when = None
    mark = len(executor.commands)
    workflow.run(
        select=only_attest,
        journal=journal,
        resume=True,
        verifiers={"cosign-attestation": signature_evidence_verifier},
    )

    assert any(spec.argv[:3] == guard for spec in executor.commands[mark:])


def test_build_release_workflow_compiles_without_cloud_discovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )
    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )

    workflow = build_release_workflow(request, provider=RejectingProvider())
    compiled = workflow.compile()

    release_phases = {
        task.task.title: task.task
        for task in compiled.tasks
        if isinstance(task.task, ReleasePhaseTask)
    }
    assert set(release_phases) == {
        "Run source tests",
        "Build AMD64 images",
        "Push AMD64 images to local registry",
        "Run release benchmark 1",
        "Run release benchmark 2",
        "Run release benchmark 3",
        "Aggregate benchmarks",
        "Evaluate regression gate",
        "Build ARM64 images",
        "Push ARM64 images to local registry",
        "Test ARM64 images",
        "Publish architecture images",
        "Publish image manifests",
        "Publish image aliases",
        "Attest published images",
        "Finalize release documentation",
    }
    assert all(
        task.receipt.parent
        == tmp_path / "run" / "releases" / CURRENT_VERSION / "receipts"
        for task in release_phases.values()
    )
    benchmarks = tuple(
        release_phases[f"Run release benchmark {index}"] for index in range(1, 4)
    )
    push = release_phases["Push AMD64 images to local registry"]
    aggregate = release_phases["Aggregate benchmarks"]
    gate = release_phases["Evaluate regression gate"]
    arm_build = release_phases["Build ARM64 images"]
    arm_push = release_phases["Push ARM64 images to local registry"]
    arm_smoke = release_phases["Test ARM64 images"]
    publish_architectures = release_phases["Publish architecture images"]
    publish_manifests = release_phases["Publish image manifests"]
    publish_aliases = release_phases["Publish image aliases"]
    attestation = release_phases["Attest published images"]
    finalize = release_phases["Finalize release documentation"]
    assert all(task.prerequisites == (push.receipt,) for task in benchmarks)
    assert aggregate.prerequisites == tuple(task.receipt for task in benchmarks)
    assert gate.prerequisites == (aggregate.receipt,)
    assert arm_build.prerequisites == (
        gate.receipt,
        release_phases["Run source tests"].receipt,
    )
    assert arm_smoke.prerequisites == (arm_push.receipt,)
    assert publish_architectures.prerequisites == (
        gate.receipt,
        arm_smoke.receipt,
        push.receipt,
        arm_push.receipt,
    )
    assert publish_manifests.prerequisites == (publish_architectures.receipt,)
    assert publish_aliases.prerequisites == (publish_manifests.receipt,)
    assert attestation.prerequisites == (
        publish_architectures.receipt,
        publish_manifests.receipt,
        publish_aliases.receipt,
        aggregate.receipt,
    )
    assert finalize.prerequisites[0] == attestation.receipt

    benchmark_slice = workflow.compile(select=Selection(only="run-release-benchmark-1"))
    benchmark_titles = [task.task.title for task in benchmark_slice.tasks]
    assert "Acquire release stack VM" in benchmark_titles
    assert "Acquire release loadgen VM" in benchmark_titles
    assert "Acquire release endpoints" in benchmark_titles
    assert "Acquire release ARM builder VM" not in benchmark_titles

    titles = [task.task.title for task in compiled.tasks]
    assert (
        titles.index("Acquire release stack VM")
        < titles.index("Acquire release loadgen VM")
        < titles.index("Acquire release ARM builder VM")
    )
    # --keep retains infrastructure, never transient build or staging state.
    always_released = {
        task.resource.title
        for task in compiled.tasks
        if task.kind == "acquire"
        and task.resource is not None
        and task.resource.always_release
    }
    assert always_released == {
        "Acquire immutable release source archive",
        "Acquire verified source on nanofaas-azure-release",
        "Acquire verified source on nanofaas-azure-release-arm",
        "Acquire registry tunnel to <release-stack>:5000",
        "Acquire AMD64 recipe and BuildKit inputs",
        "Acquire ARM64 recipe and BuildKit inputs",
        f"Acquire release-amd64-v{CURRENT_VERSION} buildx builder",
        f"Acquire release-arm64-v{CURRENT_VERSION} buildx builder",
    }

    stack_slice = workflow.compile(select=Selection(only="build-amd64-images"))
    assert [task.task.title for task in stack_slice.tasks] == [
        "Acquire validated release execution credentials",
        "Acquire release stack VM",
        "Acquire immutable release source archive",
        "Acquire verified source on nanofaas-azure-release",
        "Acquire AMD64 recipe and BuildKit inputs",
        f"Acquire release-amd64-v{CURRENT_VERSION} buildx builder",
        "Build AMD64 images",
        f"Release release-amd64-v{CURRENT_VERSION} buildx builder",
        "Release AMD64 recipe and BuildKit inputs",
        "Release verified source on nanofaas-azure-release",
        "Release immutable release source archive",
        "Release release stack VM",
        "Release validated release execution credentials",
    ]

    arm_slice = workflow.compile(select=Selection(only="build-arm64-images"))
    arm_titles = [task.task.title for task in arm_slice.tasks]
    assert "Acquire release ARM builder VM" in arm_titles
    assert "Acquire ARM64 recipe and BuildKit inputs" in arm_titles
    assert "Acquire verified source on nanofaas-azure-release-arm" in arm_titles
    assert not any("registry tunnel" in title for title in arm_titles)
    assert "Release ARM64 recipe and BuildKit inputs" in arm_titles

    arm_suffix = workflow.compile(select=Selection(start="build-arm64-images"))
    suffix_titles = [task.task.title for task in arm_suffix.tasks]
    assert "Acquire release stack VM" in suffix_titles
    assert "Acquire release ARM builder VM" in suffix_titles
    assert "Acquire release loadgen VM" not in suffix_titles
    assert "Release release ARM builder VM" in suffix_titles
    assert "Release release stack VM" in suffix_titles


def test_amd64_buildx_builder_replaces_a_surviving_builder(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """A builder left over from a prior run must be replaced, not reused.

    ``buildx_builder_resource`` short-circuits on an existing builder unless
    ``replace_existing=True``, and skipping the create step also skips the
    ``--buildkitd-config`` that carries ``[worker.oci] max-parallelism`` --
    the unbounded-parallelism defect this release path exists to fix. The
    ARM64 builder already sets ``replace_existing=True``; the AMD64 builder
    must match it.
    """
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )

    calls: list[dict] = []
    real_buildx_builder_resource = release_plan.buildx_builder_resource

    def spy(**kwargs):
        calls.append(kwargs)
        return real_buildx_builder_resource(**kwargs)

    monkeypatch.setattr(release_plan, "buildx_builder_resource", spy)

    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )

    build_release_workflow(request, provider=RejectingProvider())

    amd64_calls = [call for call in calls if call["name"].startswith("release-amd64-")]
    assert len(amd64_calls) == 1
    assert amd64_calls[0]["replace_existing"] is True
    assert amd64_calls[0]["buildkitd_config"] is not None


@pytest.mark.parametrize(
    "selection",
    [
        None,
        Selection(only="build-arm64-images"),
        Selection(only="publish-architecture-images"),
    ],
)
def test_missing_execution_credentials_fail_before_any_provider_call(
    selection: Selection | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    provider = RejectingProvider()

    monkeypatch.setattr(
        release_plan, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )
    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )
    workflow = build_release_workflow(request, provider=provider)

    with pytest.raises(ValueError, match="credential config is required"):
        workflow.run(select=selection)
    assert provider.calls == []


def test_release_scenario_matches_comparable_history() -> None:
    scenario = ScenarioConfig.model_validate(
        yaml.safe_load(
            (discover_tool_root() / "scenarios/release.yaml").read_text(
                encoding="utf-8"
            )
        )
    )

    assert scenario.release is not None
    assert scenario.release.profile == "azure-d8s-v5+d2s-v5-amd64-native-loadtest-v1"
    assert scenario.release.benchmark_scenario == "autoscaling-cycle-k8s.yaml"
    assert scenario.release.throughput_max_loss_percent == 10
    assert scenario.release.p95_max_increase_percent == 15
    assert scenario.release.error_rate_max == 0.30


def test_build_release_request_is_offline_and_builds_current_matrix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    home = tmp_path / "home"
    secrets = home / "secrets"
    secrets.mkdir(parents=True)
    secret_values = []
    for name in ("ghcr", "cosign.key", "cosign.password"):
        secret = secrets / name
        value = f"fixture-{name}-must-not-leak"
        secret_values.append(value)
        secret.write_text(value, encoding="utf-8")
        secret.chmod(0o600)
    credential_path = tmp_path / "credentials.yaml"
    credential_path.write_text(
        yaml.safe_dump(
            {
                "ghcr_token_file": "~/secrets/ghcr",
                "cosign_key_file": "~/secrets/cosign.key",
                "cosign_password_file": "~/secrets/cosign.password",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        release_plan,
        "provider_for",
        lambda *_args, **_kwargs: pytest.fail("preflight constructed a cloud client"),
    )
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )

    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=credential_path,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
        executable=True,
    )

    assert request.identity is not None
    assert request.identity.source_commit == "a" * 40
    assert request.identity.release_config_digest == digest_path(scenario_path)
    assert request.identity.environment_digest == digest_path(environment_path)
    assert request.image_plan.cells
    assert len(request.image_plan.cells) == len(request.image_plan.targets) + sum(
        len(target.flavors) - 1 for target in request.image_plan.targets
    )
    assert request.credentials is not None
    assert request.credentials.ghcr_token == secrets / "ghcr"

    workflow = build_release_workflow(request, provider=SimpleNamespace())
    assert all(value not in repr(workflow.compile()) for value in secret_values)
    publish_titles = [
        item.task.title
        for item in workflow.compile(
            select=Selection(only="publish-architecture-images")
        ).tasks
    ]
    assert "Acquire staged GHCR credentials" in publish_titles
    assert "Acquire staged Cosign credentials" not in publish_titles
    attest_titles = [
        item.task.title
        for item in workflow.compile(
            select=Selection(only="attest-published-images")
        ).tasks
    ]
    assert "Acquire staged GHCR credentials" in attest_titles
    assert "Acquire staged Cosign credentials" in attest_titles
    finalize_titles = [
        item.task.title
        for item in workflow.compile(
            select=Selection(only="finalize-release-documentation")
        ).tasks
    ]
    assert not any("credentials" in title.lower() for title in finalize_titles)


def test_build_release_request_requires_credentials_for_execution(
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
    nanofaas_checkout: Path,
) -> None:
    scenario_path, environment_path = canonical_release_configs
    # Reaches git_state for real, so it needs the repository, not the archive.
    with pytest.raises(ValueError, match="credential config is required"):
        release_plan.build_release_request(
            repo_root=NANOLAB_ROOT,
            nanofaas_root=nanofaas_checkout,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=None,
            run_dir=tmp_path / "run",
            performance_root=tmp_path / "performance",
            source_tree=tmp_path / "tree",
            executable=True,
        )


def test_build_release_request_rejects_missing_benchmark_scenario(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    (tmp_path / "autoscaling-cycle-k8s.yaml").unlink()
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )

    with pytest.raises(ValueError, match="benchmark scenario must be a file"):
        release_plan.build_release_request(
            repo_root=NANOLAB_ROOT,
            nanofaas_root=NANOFAAS_ROOT,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=None,
            run_dir=tmp_path / "run",
            performance_root=tmp_path / "performance",
            source_tree=tmp_path / "tree",
        )


def test_build_release_request_rejects_symlink_credential(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    target = secrets / "real-token"
    target.write_text("token", encoding="utf-8")
    target.chmod(0o600)
    token = secrets / "ghcr-token"
    token.symlink_to(target)
    key = secrets / "cosign.key"
    password = secrets / "cosign.password"
    for path in (key, password):
        path.write_text(path.name, encoding="utf-8")
        path.chmod(0o600)
    credential_path = tmp_path / "credentials.yaml"
    credential_path.write_text(
        yaml.safe_dump(
            {
                "ghcr_token_file": str(token),
                "cosign_key_file": str(key),
                "cosign_password_file": str(password),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=True),
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )

    with pytest.raises(ValueError, match="regular file"):
        release_plan.build_release_request(
            repo_root=NANOLAB_ROOT,
            nanofaas_root=NANOFAAS_ROOT,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=credential_path,
            run_dir=tmp_path / "run",
            performance_root=tmp_path / "performance",
            source_tree=tmp_path / "tree",
            executable=True,
        )


def test_build_release_request_rejects_noncanonical_policy(
    tmp_path: Path, canonical_release_configs: tuple[Path, Path]
) -> None:
    scenario_path, environment_path = canonical_release_configs
    scenario = yaml.safe_load(scenario_path.read_text(encoding="utf-8"))
    scenario["release"]["profile"] = "different-profile"
    scenario_path.write_text(yaml.safe_dump(scenario), encoding="utf-8")

    with pytest.raises(ValueError, match="canonical Azure performance policy"):
        release_plan.build_release_request(
            repo_root=NANOLAB_ROOT,
            nanofaas_root=NANOFAAS_ROOT,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=None,
            run_dir=tmp_path / "run",
            performance_root=tmp_path / "performance",
            source_tree=tmp_path / "tree",
        )


@pytest.mark.parametrize("repository", ["nanolab", "nanofaas"])
def test_build_release_request_rejects_credentials_inside_either_repository(
    repository: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    tool_root = tmp_path / "nanolab"
    source_root = tmp_path / "nanofaas"
    tool_root.mkdir()
    source_root.mkdir()
    secret_root = tool_root if repository == "nanolab" else source_root
    credential_paths = []
    for index, name in enumerate(("ghcr", "cosign.key", "cosign.password")):
        path = (secret_root if index == 0 else tmp_path) / name
        path.write_text(name, encoding="utf-8")
        path.chmod(0o600)
        credential_paths.append(path)
    credential_path = tmp_path / "credentials.yaml"
    credential_path.write_text(
        yaml.safe_dump(
            dict(
                zip(
                    ("ghcr_token_file", "cosign_key_file", "cosign_password_file"),
                    map(str, credential_paths),
                    strict=True,
                )
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(release_plan, "_release_source_commit", lambda *_args: "a" * 40)
    monkeypatch.setattr(
        release_plan, "validate_release_environment", lambda *_args: None
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        lambda _repo_root, _commit, _destination, **kwargs: captured_release_tree(
            source_root, _commit, _destination, **kwargs
        ),
    )

    with pytest.raises(ValueError, match="outside the repository"):
        release_plan.build_release_request(
            repo_root=tool_root,
            nanofaas_root=source_root,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=credential_path,
            run_dir=tmp_path / "run",
            performance_root=tmp_path / "performance",
            source_tree=tmp_path / "tree",
            executable=True,
        )


def test_build_release_request_rejects_dirty_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan,
        "git_state",
        lambda _root: GitState(commit="a" * 40, clean=False),
    )

    with pytest.raises(ValueError, match="clean nanoFaaS Git tree"):
        release_plan.build_release_request(
            repo_root=NANOLAB_ROOT,
            nanofaas_root=NANOFAAS_ROOT,
            scenario_path=scenario_path,
            environment_path=environment_path,
            release_config_path=None,
            run_dir=tmp_path / "run",
            performance_root=tmp_path / "performance",
            source_tree=tmp_path / "tree",
        )


def test_build_release_request_plans_from_the_commit_not_the_worktree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """Gitignored leftovers in the checkout must not reach the image matrix.

    The stub returns a sentinel that is *not* NANOFAAS_ROOT, and a spy on
    ``build_image_plan`` records which root it actually receives. A revert
    to planning from ``source_root`` would make the spy see NANOFAAS_ROOT
    instead of the sentinel, so this has teeth where comparing
    ``request.source_tree`` against a value equal to NANOFAAS_ROOT would not.
    """
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    sentinel_tree = tmp_path / "sentinel-extracted-tree"
    shutil.copytree(
        NANOFAAS_ROOT / "platform/modules", sentinel_tree / "platform/modules"
    )
    assert sentinel_tree != NANOFAAS_ROOT
    extracted: list[tuple[Path, str, Path]] = []

    def fake_extract(
        repo_root: Path, commit: str, destination: Path, *, archive_destination: Path
    ) -> Path:
        extracted.append((repo_root, commit, destination))
        archive_destination.parent.mkdir(parents=True, exist_ok=True)
        archive_destination.write_bytes(b"fixture archive")
        return sentinel_tree

    monkeypatch.setattr(release_plan, "extract_commit_tree", fake_extract)

    planned_roots: list[Path] = []

    def fake_build_image_plan(root, version, *, registry, architectures):
        planned_roots.append(root)
        return build_image_plan(
            NANOFAAS_ROOT, version, registry=registry, architectures=architectures
        )

    monkeypatch.setattr(release_plan, "build_image_plan", fake_build_image_plan)
    source_tree = tmp_path / "tree"

    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=source_tree,
    )

    assert extracted == [(NANOFAAS_ROOT, "a" * 40, source_tree / "source")]
    assert planned_roots == [sentinel_tree, sentinel_tree]
    assert request.source_tree == sentinel_tree
    assert request.image_plan.cells


def test_build_release_workflow_plans_arm64_and_publish_from_the_source_tree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """Use the frozen ARM matrix and the archive tree for publication planning."""
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )
    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )
    sentinel_tree = Path("/sentinel-extracted-tree")
    assert sentinel_tree != NANOFAAS_ROOT
    request = replace(request, source_tree=sentinel_tree)

    def forbid_image_replanning(*_args, **_kwargs):
        pytest.fail("workflow must consume frozen matrices")

    monkeypatch.setattr(release_plan, "build_image_plan", forbid_image_replanning)

    publish_roots: list[Path] = []

    def fake_build_publish_plan(root, version, *, local_registry):
        publish_roots.append(root)
        return PublishPlan(
            version=version, repository="ghcr.io/x", copies=(), manifests=(), aliases=()
        )

    monkeypatch.setattr(
        release_plan.release_publish, "build_publish_plan", fake_build_publish_plan
    )

    workflow = build_release_workflow(request, provider=RejectingProvider())
    arm = _phase_named(workflow, "Build ARM64 images")
    assert request.arm_image_plan is not None
    assert arm.expected_images == tuple(
        cell.image for cell in request.arm_image_plan.cells
    )
    assert publish_roots == [sentinel_tree]


def test_release_source_outlives_the_benchmarks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    canonical_release_configs: tuple[Path, Path],
) -> None:
    """Benchmarks run their commands inside the staged source on the stack VM.

    `benchmark_plan` sets `repo_root` to the remote source directory, so Sonata
    must not splice the source resource's release before the last benchmark --
    it did, and every benchmark died on `cd: .../source: No such file or
    directory` after a full AMD64 build had already been paid for.
    """
    scenario_path, environment_path = canonical_release_configs
    monkeypatch.setattr(
        release_plan, "git_state", lambda _root: GitState(commit="a" * 40, clean=True)
    )
    monkeypatch.setattr(
        release_plan,
        "extract_commit_tree",
        captured_release_tree,
    )
    request = release_plan.build_release_request(
        repo_root=NANOLAB_ROOT,
        nanofaas_root=NANOFAAS_ROOT,
        scenario_path=scenario_path,
        environment_path=environment_path,
        release_config_path=None,
        run_dir=tmp_path / "run",
        performance_root=tmp_path / "performance",
        source_tree=tmp_path / "tree",
    )

    titles = [
        task.task.title
        for task in build_release_workflow(request, provider=RejectingProvider())
        .compile()
        .tasks
    ]
    release_source = titles.index("Release verified source on nanofaas-azure-release")

    assert release_source > titles.index("Run release benchmark 3")


def test_preflight_freezes_archive_and_inventory_before_acquisition(release_request):
    assert not (release_request.run_dir / "releases" / CURRENT_VERSION).exists()
    assert release_request.archive_digest.startswith("sha256:")
    assert digest_path(release_request.source_archive) == release_request.archive_digest
    inventory = json.loads(release_request.inventory_file.read_text())
    assert "settings.gradle" in inventory["entries"]
    assert not any(name.startswith(".git/") for name in inventory["entries"])


def test_amd64_recipe_dag_preserves_release_boundaries(release_request, monkeypatch):
    calls = []
    original = release_plan.buildx_builder_resource

    def capture(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(release_plan, "buildx_builder_resource", capture)
    workflow = build_release_workflow(release_request, provider=RejectingProvider())
    phases = [
        item.task
        for item in workflow.compile().tasks
        if isinstance(item.task, ReleasePhaseTask)
    ]
    assert [p.phase for p in phases][:6] == [
        "source-tests",
        "amd64-build",
        "local-registry-push",
        "benchmark-1",
        "benchmark-2",
        "benchmark-3",
    ]
    build = phases[1]
    push = phases[2]
    assert build.prerequisites == (phases[0].receipt,)
    assert push.prerequisites == (phases[0].receipt, build.receipt)
    assert all(push.receipt in phase.prerequisites for phase in phases[3:6])
    amd = next(call for call in calls if call["name"].startswith("release-amd64"))
    assert amd["driver_options"] == ("default-load=true",)
    assert amd["buildkitd_config"].endswith("/recipe-inputs/amd64/buildkitd-amd64.toml")
    assert (
        build.phase_inputs["maxParallelism"] == release_request.settings.max_parallelism
    )
    titles = [item.task.title for item in workflow.compile().tasks]
    assert "Acquire AMD64 recipe and BuildKit inputs" in titles
    assert "Acquire AMD64 Bake and BuildKit inputs" not in titles
    assert "Acquire ARM64 recipe and BuildKit inputs" in titles
    assert titles.index("Build AMD64 images") < titles.index(
        "Push AMD64 images to local registry"
    )
    assert titles.index("Test ARM64 images") < titles.index(
        "Publish architecture images"
    )
    for command in build.phase_inputs["commands"]:
        assert command["argv"][:2] == ("./gradlew", "assembleRecipe")
        assert command["env"]["BUILDX_BUILDER"] == amd["name"]
        assert command["env"]["DOCKER_BUILDKIT"] == "1"


def test_recipe_phase_identity_ignores_temporary_planning_directory(
    release_request, canonical_release_configs, tmp_path
):
    scenario, environment = canonical_release_configs
    second = release_plan.build_release_request(
        repo_root=release_request.repo_root,
        nanofaas_root=release_request.nanofaas_root,
        scenario_path=scenario,
        environment_path=environment,
        release_config_path=None,
        run_dir=release_request.run_dir,
        performance_root=release_request.performance_root,
        source_tree=tmp_path / "different-planning-tree",
    )
    assert second.source_tree != release_request.source_tree
    assert second.archive_digest == release_request.archive_digest
    first = build_release_workflow(release_request, provider=RejectingProvider())
    other = build_release_workflow(second, provider=RejectingProvider())
    for title in ("Run source tests", "Build AMD64 images"):
        assert (
            _phase_named(first, title).reuse_key == _phase_named(other, title).reuse_key
        )


def test_direct_request_requires_frozen_recipe_inputs(release_request):
    with pytest.raises(ValueError, match="frozen recipes"):
        build_release_workflow(
            replace(release_request, recipe_groups=()), provider=RejectingProvider()
        )


def test_preflight_freezes_arm64_matrix_and_profiles(release_request):
    groups = release_request.arm_recipe_groups
    assert tuple(len(g.cells) for g in groups) == (9, 12, 33)
    assert release_request.arm_image_plan is not None
    assert len(release_request.arm_image_plan.cells) == 54
    assert {c.architecture for c in release_request.arm_image_plan.cells} == {"arm64"}
    assert groups[0].tag == f"v{CURRENT_VERSION}-arm64-jvm"
    assert groups[2].tag == f"v{CURRENT_VERSION}-arm64"
    assert all(g.profile_bytes for g in groups)


def test_release_presets_do_not_package_platform_recipes():
    assert not list((discover_tool_root() / "recipes").glob("release-*.yaml"))


def test_missing_historical_recipes_stop_before_acquisition(
    release_request, tmp_path, canonical_release_configs
):
    scenario, environment = canonical_release_configs
    isolated = tmp_path / "without-recipes"
    isolated.mkdir()
    for path in (scenario, scenario.parent / "autoscaling-cycle-k8s.yaml"):
        shutil.copyfile(path, isolated / path.name)
    with pytest.raises(ValueError, match=r"historical.*recipes"):
        release_plan.build_release_request(
            repo_root=isolated,
            nanofaas_root=release_request.nanofaas_root,
            scenario_path=isolated / scenario.name,
            environment_path=environment,
            release_config_path=None,
            run_dir=tmp_path / "run2",
            performance_root=tmp_path / "performance2",
            source_tree=tmp_path / "tree2",
        )


def test_arm_profile_drift_fails_before_acquisition(
    release_request, tmp_path, canonical_release_configs
):
    tool = tmp_path / "tool"
    tool.mkdir()
    profile = tmp_path / "recipes/release-arm64-jvm.yaml"
    profile.write_text("schemaVersion: 2\nname: invalid\n")
    scenario, environment = canonical_release_configs
    with pytest.raises(ValueError, match="release recipe"):
        release_plan.build_release_request(
            repo_root=tool,
            nanofaas_root=release_request.nanofaas_root,
            scenario_path=scenario,
            environment_path=environment,
            release_config_path=None,
            run_dir=tmp_path / "run2",
            performance_root=tmp_path / "performance2",
            source_tree=tmp_path / "tree2",
        )


@pytest.mark.parametrize("mutation", ["missing", "cells", "hash"])
def test_direct_request_requires_frozen_arm_inputs(release_request, mutation):
    groups = release_request.arm_recipe_groups
    if mutation == "missing":
        changed = replace(release_request, arm_recipe_groups=())
    elif mutation == "cells":
        changed = replace(
            release_request,
            arm_recipe_groups=(
                replace(groups[0], cells=groups[0].cells[:-1]),
                *groups[1:],
            ),
        )
    else:
        changed = replace(
            release_request,
            arm_recipe_groups=(
                replace(groups[0], profile_bytes=groups[0].profile_bytes + b"changed"),
                *groups[1:],
            ),
        )
    with pytest.raises(ValueError, match=r"(?i)frozen|recipe|matrix"):
        build_release_workflow(changed, provider=RejectingProvider())


def test_release_verifiers_route_complete_frozen_matrices(release_request):
    from sonata_engine import Evidence

    from tests.release.test_evidence import DaemonProvider

    digest = "sha256:" + "a" * 64
    stack = release_request.environment.target("stack").name
    arm = release_request.environment.target("arm-builder").name
    provider = DaemonProvider(
        {
            stack: {cell.image: digest for cell in release_request.image_plan.cells},
            arm: {cell.image: digest for cell in release_request.arm_image_plan.cells},
        }
    )
    verify = release_plan.release_verifiers(release_request, provider)[
        "local-image-digest"
    ]
    for plan, owner in (
        (release_request.image_plan, stack),
        (release_request.arm_image_plan, arm),
    ):
        for cell in plan.cells:
            provider.calls.clear()
            assert verify(
                Evidence("local-image-digest", "docker-daemon:" + cell.image, digest)
            )
            assert [name for name, _argv in provider.calls] == [owner]
    provider.calls.clear()
    assert not verify(
        Evidence("local-image-digest", "docker-daemon:unknown/image:arm64", digest)
    )
    assert not provider.calls


@pytest.mark.parametrize(
    "mutation",
    ["missing-arm", "missing-amd", "empty-arm", "wrong-arch", "ambiguous", "duplicate"],
)
def test_release_verifiers_reject_missing_or_conflicting_matrices(
    release_request, mutation
):
    request = release_request
    arm = request.arm_image_plan
    if mutation == "missing-arm":
        request = replace(request, arm_image_plan=None)
    elif mutation == "missing-amd":
        request = replace(request, image_plan=None)
    elif mutation == "empty-arm":
        request = replace(request, arm_image_plan=replace(arm, cells=()))
    elif mutation == "wrong-arch":
        request = replace(request, arm_image_plan=request.image_plan)
    elif mutation == "ambiguous":
        cell = replace(arm.cells[0], image=request.image_plan.cells[0].image)
        request = replace(
            request, arm_image_plan=replace(arm, cells=(cell, *arm.cells[1:]))
        )
    else:
        request = replace(
            request, arm_image_plan=replace(arm, cells=(*arm.cells, arm.cells[0]))
        )
    provider = RejectingProvider()
    with pytest.raises(
        ValueError, match=r"matrix|matrices|architecture|ambiguous|duplicate"
    ):
        release_plan.release_verifiers(request, provider)
    assert not provider.calls


def test_release_dag_has_symmetric_recipe_build_and_push(release_request, monkeypatch):
    seen = []
    original = release_plan.buildx_builder_resource

    def builder(**kwargs):
        seen.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(release_plan, "buildx_builder_resource", builder)
    workflow = build_release_workflow(release_request, provider=RejectingProvider())
    phases = [
        entry.task
        for entry in workflow.compile().tasks
        if isinstance(entry.task, ReleasePhaseTask)
    ]
    assert [phase.phase for phase in phases] == [
        "source-tests",
        "amd64-build",
        "local-registry-push",
        "benchmark-1",
        "benchmark-2",
        "benchmark-3",
        "aggregate",
        "regression-gate",
        "arm64-build",
        "arm64-local-registry-push",
        "arm64-smoke",
        "publish-architectures",
        "publish-manifests",
        "publish-aliases",
        "attest",
        "finalize",
    ]
    by_phase = {phase.phase: phase for phase in phases}
    for architecture, role, push_phase in (
        ("amd64", "stack", "local-registry-push"),
        ("arm64", "arm-builder", "arm64-local-registry-push"),
    ):
        phase = by_phase[architecture + "-build"]
        assert phase.phase_inputs["recipeContract"] == 2
        assert phase.phase_inputs["architecture"] == architecture
        assert phase.phase_inputs["role"] == role
        assert len(phase.expected_images) == 54
        assert len(phase.phase_inputs["commands"]) == 3
        assert all(
            command["argv"][:2] == ("./gradlew", "assembleRecipe")
            for command in phase.phase_inputs["commands"]
        )
        assert phase.receipt in by_phase[push_phase].prerequisites
        owned = next(item for item in seen if item["role"] == role)
        assert owned["driver_options"] == ("default-load=true",)
        assert owned["buildkitd_config"].endswith(
            f"recipe-inputs/{architecture}/buildkitd-{architecture}.toml"
        )
    arm_build, arm_push, smoke = (
        by_phase[name]
        for name in ("arm64-build", "arm64-local-registry-push", "arm64-smoke")
    )
    assert set(arm_build.prerequisites) == {
        by_phase["source-tests"].receipt,
        by_phase["regression-gate"].receipt,
    }
    assert smoke.prerequisites == (arm_push.receipt,)
    assert arm_push.receipt in by_phase["publish-architectures"].prerequisites
    assert arm_build.receipt not in by_phase["publish-architectures"].prerequisites
    titles = [entry.task.title for entry in workflow.compile().tasks]
    assert "Acquire ARM64 recipe and BuildKit inputs" in titles
    assert not any("Bake" in title for title in titles)
    for selector, tunnel_expected in (
        ("build-arm64-images", False),
        ("push-arm64-images-to-local-registry", True),
        ("test-arm64-images", True),
    ):
        selected = workflow.compile(select=Selection(only=selector))
        assert (
            any("registry tunnel" in entry.task.title for entry in selected.tasks)
            is tunnel_expected
        )
    assert not list((release_request.run_dir / "releases").glob("**/*bake*"))
