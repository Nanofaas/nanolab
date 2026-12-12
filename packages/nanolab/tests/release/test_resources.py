from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from sonata_engine import Resource, Task, TaskInputs, TaskOutcome, Workflow

import nanolab.release.resources as release_resources
from nanolab.config.environment import EnvironmentConfig
from nanolab.release.model import ArtifactEvidence
from nanolab.release.resources import (
    ReleaseResources,
    cosign_credentials_resource,
    ghcr_credentials_resource,
)
from nanolab.tasks.resource_tasks import acquire_now, release_now, resource_of


def _environment() -> EnvironmentConfig:
    return EnvironmentConfig.model_validate(
        {
            "provider": "azure",
            "roles": {
                "stack": {"name": "nanofaas-azure-release", "disk": "128G"},
                "loadgen": {"name": "nanofaas-azure-release-loadgen", "disk": "30G"},
                "arm-builder": {"name": "nanofaas-azure-release-arm", "disk": "64G"},
            },
            "azure": {
                "resource_group": "release-rg",
                "location": "westeurope",
                "vm_size": "Standard_D8s_v5",
                "loadgen_vm_size": "Standard_D2s_v5",
                "arm_vm_size": "Standard_D8ps_v5",
                "image_urn": "Canonical:ubuntu-24_04-lts:server:24.04.202607140",
                "arm_image_urn": (
                    "Canonical:ubuntu-24_04-lts:server-arm64:24.04.202607140"
                ),
                "operator_source_cidr": "8.8.8.8/32",
            },
        }
    )


def test_execution_guard_validates_metadata_before_cloud_resource(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class Credentials:
        def validate(self, *, repo_root: Path):
            events.append(f"validate:{repo_root.name}")
            return self

    guard = release_resources.release_execution_guard(
        Credentials(), repo_roots=(tmp_path / "tool", tmp_path / "source")
    )
    cloud = resource_of(
        "Acquire cloud",
        lambda _inputs: events.append("cloud"),
        lambda _inputs, _value: None,
        requires=(guard,),
    )

    @dataclass
    class Consume(Task[None]):
        title: str = "Consume cloud"

        def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
            del inputs
            return TaskOutcome()

    workflow = Workflow("guard-order")
    workflow.add(Consume(), requires=(cloud,))
    workflow.run()

    assert events == ["validate:tool", "validate:source", "cloud"]


class FakeProvider:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.fail_ensure: str | None = None
        self.fail_facts: str | None = None
        self.restrictions: list[tuple[str, tuple[int, ...], tuple[str, ...], int]] = []
        self.hosts = {
            "nanofaas-azure-release": "20.0.0.10",
            "nanofaas-azure-release-loadgen": "20.0.0.11",
            "nanofaas-azure-release-arm": "20.0.0.12",
        }

    def vm_exists(self, request) -> bool:
        return False

    def ensure_running(self, request):
        name = request.name
        self.events.append(f"ensure:{name}")
        if name == self.fail_ensure:
            raise RuntimeError(f"ensure failed: {name}")
        return SimpleNamespace(return_code=0)

    def connection_host(self, request):
        return self.hosts[request.name]

    def teardown(self, request):
        self.events.append(f"destroy:{request.name}")
        return SimpleNamespace(return_code=0)

    def release_vm_facts(self, request):
        name = request.name
        self.events.append(f"facts:{name}")
        if name == self.fail_facts:
            return SimpleNamespace(
                location="westeurope",
                vm_size="wrong",
                disk_size_gb=30,
                image_urn="wrong",
            )
        loadgen = name.endswith("-loadgen")
        arm = name.endswith("-arm")
        return SimpleNamespace(
            location="westeurope",
            vm_size=(
                "Standard_D8ps_v5"
                if arm
                else "Standard_D2s_v5"
                if loadgen
                else "Standard_D8s_v5"
            ),
            disk_size_gb=64 if arm else 30 if loadgen else 128,
            image_urn=(
                "Canonical:ubuntu-24_04-lts:server-arm64:24.04.202607140"
                if arm
                else "Canonical:ubuntu-24_04-lts:server:24.04.202607140"
            ),
        )

    def restrict_inbound_sources(
        self, request, *, ports, source_cidrs, priority_base=1010
    ) -> None:
        self.events.append(f"restrict:{request.name}:{','.join(map(str, ports))}")
        self.restrictions.append((request.name, ports, source_cidrs, priority_base))


@dataclass
class ConsumeEndpoints(Task[None]):
    endpoints: Resource[release_resources.ReleaseEndpoints]
    title: str = "Consume release endpoints"

    def run(self, inputs: TaskInputs) -> TaskOutcome[None]:
        endpoints = inputs.resource(self.endpoints)
        assert endpoints.control_plane == "http://20.0.0.10:30080"
        assert endpoints.prometheus == "http://20.0.0.10:30090"
        return TaskOutcome(value=None)


def _workflow(
    provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    ledger: Path | None = None,
) -> tuple[Workflow, ReleaseResources]:
    def bootstrap(_provider, _root, role, _request, _info) -> None:
        provider.events.append(f"bootstrap:{role}")

    monkeypatch.setattr(release_resources, "_bootstrap_role", bootstrap)
    resources = release_resources.build_release_resources(
        _environment(), Path("/repo"), provider, ledger=ledger
    )
    workflow = Workflow("release-resources")
    workflow.add(
        ConsumeEndpoints(resources.endpoints),
        requires=(*resources.vms, resources.endpoints),
    )
    return workflow, resources


def test_a_release_resumes_onto_the_vms_its_ledger_owns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A resumed release re-runs its acquires against VMs it launched itself.

    The ledger is what tells them from an operator's VMs of the same names.
    """
    ledger = tmp_path / "owned-vms"
    ledger.mkdir()
    for name in ("nanofaas-azure-release", "nanofaas-azure-release-loadgen"):
        (ledger / name).touch()
    provider = FakeProvider()
    monkeypatch.setattr(provider, "vm_exists", lambda request: True)
    workflow, _resources = _workflow(provider, monkeypatch, ledger)

    with pytest.raises(RuntimeError, match="nanofaas-azure-release-arm"):
        workflow.run()

    ensured = [event for event in provider.events if event.startswith("ensure:")]
    assert ensured == [
        "ensure:nanofaas-azure-release",
        "ensure:nanofaas-azure-release-loadgen",
    ]


def test_release_resources_acquire_verify_secure_and_bootstrap_in_role_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider()
    workflow, _resources = _workflow(provider, monkeypatch)

    workflow.run()

    assert [
        event
        for event in provider.events
        if event.startswith(("ensure:", "facts:", "bootstrap:"))
    ] == [
        "ensure:nanofaas-azure-release",
        "facts:nanofaas-azure-release",
        "bootstrap:stack",
        "ensure:nanofaas-azure-release-loadgen",
        "facts:nanofaas-azure-release-loadgen",
        "bootstrap:loadgen",
        "ensure:nanofaas-azure-release-arm",
        "facts:nanofaas-azure-release-arm",
        "bootstrap:arm-builder",
    ]
    assert provider.restrictions == [
        (
            "nanofaas-azure-release",
            (30080, 30081, 30090),
            ("8.8.8.8/32",),
            1010,
        ),
        (
            "nanofaas-azure-release",
            (30080, 30081, 30090),
            ("20.0.0.11/32", "8.8.8.8/32"),
            1010,
        ),
        (
            "nanofaas-azure-release",
            (5000,),
            ("20.0.0.12/32",),
            1020,
        ),
    ]
    assert [event for event in provider.events if event.startswith("destroy:")] == [
        "destroy:nanofaas-azure-release-arm",
        "destroy:nanofaas-azure-release-loadgen",
        "destroy:nanofaas-azure-release",
    ]


def test_failed_ensure_compensates_and_cleans_up_already_acquired_vms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider()
    provider.fail_ensure = "nanofaas-azure-release-loadgen"
    workflow, _resources = _workflow(provider, monkeypatch)

    with pytest.raises(RuntimeError, match="ensure failed"):
        workflow.run()

    assert [event for event in provider.events if event.startswith("destroy:")] == [
        "destroy:nanofaas-azure-release-loadgen",
        "destroy:nanofaas-azure-release",
    ]


def test_post_ensure_fact_failure_stops_before_bootstrap_and_compensates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider()
    provider.fail_facts = "nanofaas-azure-release-loadgen"
    workflow, _resources = _workflow(provider, monkeypatch)

    with pytest.raises(RuntimeError, match="facts mismatch"):
        workflow.run()

    assert "bootstrap:loadgen" not in provider.events
    assert [event for event in provider.events if event.startswith("destroy:")] == [
        "destroy:nanofaas-azure-release-loadgen",
        "destroy:nanofaas-azure-release",
    ]


def test_keep_retains_what_did_not_ask_to_be_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`keep` holds everything back except resources that declared otherwise.

    The VMs and whatever lives on them are what `--keep` is for -- expensive to
    rebuild. A resource that must not survive the run says so itself, which is
    how the credential resources stay safe without anyone classifying them.
    """
    provider = FakeProvider()
    workflow, resources = _workflow(provider, monkeypatch)
    released: list[str] = []
    staged = resource_of(
        "Acquire staged input",
        lambda _inputs: "input",
        lambda _inputs, _value: released.append("staged"),
        requires=(resources.endpoints,),
    )
    secret = resource_of(
        "Acquire staged secret",
        lambda _inputs: "secret",
        lambda _inputs, _value: released.append("secret"),
        requires=(resources.endpoints,),
        always_release=True,
    )
    workflow.add(
        ConsumeEndpoints(resources.endpoints),
        requires=(staged, secret, resources.endpoints),
    )
    workflow.keep = True

    workflow.run()

    assert released == ["secret"]
    assert not [event for event in provider.events if event.startswith("destroy:")]
    assert all(not resource.always_release for resource in resources.vms)


def test_release_credentials_never_survive_a_kept_run() -> None:
    """Assert released credentials never survive a kept run.

    The one declaration the whole inversion rests on: a GHCR token or a Cosign
    signing key left on a retained VM is signing authority handed to whoever gets
    that VM or a snapshot of its disk.
    """
    ghcr = ghcr_credentials_resource(
        provider=object(),
        request=object(),
        username="user",
        token_file=Path("/tmp/token"),
    )
    cosign = cosign_credentials_resource(
        provider=object(),
        request=object(),
        key_file=Path("/tmp/key"),
        password_file=Path("/tmp/password"),
    )

    assert ghcr.always_release is True
    assert cosign.always_release is True


def test_source_archive_is_created_once_and_checksum_verified_on_stack_and_arm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    staged: list[tuple[object, str]] = []
    digest = "sha256:" + "d" * 64

    def create(_root: Path, _commit: str, destination: Path) -> ArtifactEvidence:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"archive")
        return ArtifactEvidence("local", str(destination), digest)

    def stage(_provider, request, **kwargs) -> None:
        assert kwargs["expected_digest"] == digest
        staged.append((request, kwargs["remote_source_dir"]))

    monkeypatch.setattr(release_resources, "create_source_archive", create)
    monkeypatch.setattr(release_resources, "stage_source_archive", stage)
    stack, arm = object(), object()
    resources = release_resources.build_release_source_resources(
        repo_root=tmp_path,
        commit="a" * 40,
        run_dir=tmp_path / "run",
        remote_source_dir="/home/user/nanofaas-release/v1/source",
        remote_archive="/home/user/nanofaas-release/v1/source.tar",
        provider=SimpleNamespace(exec_argv=lambda *_args, **_kwargs: None),
        stack_request=stack,
        arm_request=arm,
    )
    assert all(
        resource.always_release
        for resource in (resources.local, resources.stack, resources.arm)
    )
    # Acquire/release directly keeps the contract test independent of a dummy task.
    local = acquire_now(resources.local, TaskInputs.empty())
    inputs = TaskInputs._for_resources({resources.local: local}, {resources.local})
    acquire_now(resources.stack, inputs)
    acquire_now(resources.arm, inputs)

    assert staged == [
        (stack, "/home/user/nanofaas-release/v1/source"),
        (arm, "/home/user/nanofaas-release/v1/source"),
    ]


@pytest.mark.parametrize(
    ("source", "archive"),
    [
        ("relative/source", "relative/source.tar"),
        ("/", "/source.tar"),
        (
            "/home/user/nanofaas-release/v1/../source",
            "/home/user/nanofaas-release/v1/source.tar",
        ),
        ("/tmp/source", "/tmp/source.tar"),
        (
            "/home/user/nanofaas-release/v1/source",
            "/home/user/nanofaas-release/v2/source.tar",
        ),
        (
            "/home/user/nanofaas-release/v1/source.tar",
            "/home/user/nanofaas-release/v1/source",
        ),
    ],
)
def test_release_source_resources_reject_unsafe_remote_paths(
    source: str, archive: str, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="release remote"):
        release_resources.build_release_source_resources(
            repo_root=tmp_path,
            commit="a" * 40,
            run_dir=tmp_path,
            remote_source_dir=source,
            remote_archive=archive,
            provider=object(),
            stack_request=object(),
            arm_request=object(),
        )


def test_source_resource_normal_release_propagates_remote_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / "run" / "source.tar"
    digest = "sha256:" + "a" * 64
    monkeypatch.setattr(
        release_resources,
        "create_source_archive",
        lambda _root, _commit, destination: (
            destination.parent.mkdir(parents=True, exist_ok=True),
            destination.write_bytes(b"source"),
            ArtifactEvidence("local", str(destination), digest),
        )[-1],
    )
    monkeypatch.setattr(
        release_resources, "stage_source_archive", lambda *_args, **_kwargs: None
    )

    class Provider:
        def exec_argv(self, _request, _argv, **_kwargs):
            return SimpleNamespace(return_code=1, stdout="", stderr="cleanup failed")

    resources = release_resources.build_release_source_resources(
        repo_root=tmp_path,
        commit="a" * 40,
        run_dir=archive.parent,
        remote_source_dir="/home/user/nanofaas-release/v1/source",
        remote_archive="/home/user/nanofaas-release/v1/source.tar",
        provider=Provider(),
        stack_request=object(),
        arm_request=object(),
    )
    local = acquire_now(resources.local, TaskInputs.empty())
    inputs = TaskInputs._for_resources({resources.local: local}, {resources.local})
    state = acquire_now(resources.stack, inputs)

    with pytest.raises(RuntimeError, match="cleanup failed"):
        release_now(resources.stack, inputs, state)


@pytest.mark.parametrize("alteration", ["changed", "missing"])
def test_source_resource_preflight_failure_preserves_remote_contents(
    monkeypatch, tmp_path, alteration
):
    import hashlib
    import subprocess

    remote_prefix = "/home/user/nanofaas-release/v1"
    remote = tmp_path / "remote"
    (remote / "source").mkdir(parents=True)
    (remote / "source" / "previous").write_bytes(b"previous application")
    (remote / "source.tar").write_bytes(b"previous archive")
    calls = []

    class Provider:
        def exec_argv(self, request, argv, **kwargs):
            calls.append(argv)
            result = subprocess.run(
                tuple(value.replace(remote_prefix, str(remote)) for value in argv),
                capture_output=True,
                text=True,
                check=False,
            )
            return SimpleNamespace(
                return_code=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
            )

        def transfer_to(self, request, *, source, destination):
            raise AssertionError("preflight failure must not transfer")

    def create(_root, _commit, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"source")
        return ArtifactEvidence(
            "local", str(destination), "sha256:" + hashlib.sha256(b"source").hexdigest()
        )

    monkeypatch.setattr(release_resources, "create_source_archive", create)
    resources = release_resources.build_release_source_resources(
        repo_root=tmp_path,
        commit="a" * 40,
        run_dir=tmp_path / "run",
        remote_source_dir=remote_prefix + "/source",
        remote_archive=remote_prefix + "/source.tar",
        provider=Provider(),
        stack_request=object(),
        arm_request=object(),
    )
    evidence = acquire_now(resources.local, TaskInputs.empty())
    archive = Path(evidence.reference)
    if alteration == "changed":
        archive.write_bytes(b"changed after local acquisition")
        error, message = RuntimeError, "changed"
    else:
        archive.unlink()
        error, message = FileNotFoundError, "source.tar"
    inputs = TaskInputs._for_resources({resources.local: evidence}, {resources.local})
    with pytest.raises(error, match=message):
        acquire_now(resources.stack, inputs)
    assert not calls
    assert (remote / "source" / "previous").read_bytes() == b"previous application"
    assert (remote / "source.tar").read_bytes() == b"previous archive"


@pytest.mark.parametrize("role", ["stack", "loadgen", "arm-builder"])
def test_release_bootstrap_refreshes_cached_azure_login_groups(
    tmp_path, monkeypatch, role
):
    import io

    from azure_vm._backend import FakeBackend
    from azure_vm.vm import AzureVM
    from sonata_tasks.vm.azure import AzureVmProvider

    from nanolab.application.vm_provider import vm_request_for_role
    from nanolab.tasks.vm.models import VmInfo

    group_added = False

    class SshOutput(io.BytesIO):
        def __init__(self, data: bytes, code: int):
            super().__init__(data)
            self.channel = SimpleNamespace(recv_exit_status=lambda: code)

    class SshSession:
        def __init__(self):
            self.has_docker_group = group_added

        def get_transport(self):
            return SimpleNamespace(
                is_active=lambda: True, is_authenticated=lambda: True
            )

        def exec_command(self, command):
            assert "docker info" in command
            code = 0 if self.has_docker_group else 1
            stdout = SshOutput(b"docker-ready" if code == 0 else b"", code)
            return None, stdout, io.BytesIO(b"permission denied" if code else b"")

        def close(self):
            pass

    vm = AzureVM("release", tmp_path, FakeBackend())
    # azure-vm-sdk >= 0.9.2 returns the session, its keepalive watchdog (none
    # for this fake) and the host it reached.
    monkeypatch.setattr(vm, "_connect_ssh", lambda: (SshSession(), None, "20.0.0.10"))
    provider = AzureVmProvider(tmp_path)
    monkeypatch.setattr(provider, "_vm", lambda _request: vm)
    request = vm_request_for_role(_environment(), role)
    assert request.name is not None
    info = VmInfo(
        name=request.name,
        host="20.0.0.10",
        user=request.user,
        home=f"/home/{request.user}",
    )
    monkeypatch.setattr(
        release_resources,
        "retarget_cloud_operations",
        lambda _provider, _context, operations: operations,
    )

    def provision(*_args, **_kwargs):
        nonlocal group_added
        # An authenticated transport already exists when Ansible updates groups.
        assert provider.exec_argv(request, ("docker", "info")).return_code == 1
        group_added = True

    monkeypatch.setattr(release_resources, "run_bootstrap_operations", provision)
    release_resources._bootstrap_role(provider, tmp_path, role, request, info)
    result = provider.exec_argv(request, ("docker", "info"))
    assert result.return_code == 0, result.stderr
    assert result.stdout == "docker-ready"
