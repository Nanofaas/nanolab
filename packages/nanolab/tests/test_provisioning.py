from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from nanolab.application.provisioning import provision_environment
from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.tasks.provisioning.bootstrap import OWN_STDIN
from nanolab.workspace.paths import bundled_assets_root, discover_tool_root


@dataclass
class _Result:
    return_code: int = 0
    stdout: str = ""
    stderr: str = ""


class RecordingShell:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self.events = events
        self.fail_playbook: str | None = None
        self.maven_receipt_seen = False

    def run(self, command, /, *, cwd=None, env=None, dry_run=False):
        argv = tuple(command)
        # Every host bootstrap command arrives behind its own-stdin wrapper.
        assert argv[: len(OWN_STDIN)] == OWN_STDIN
        argv = argv[len(OWN_STDIN) :]
        self.events.append(("command", argv))
        if argv[0] == "rsync" and "nanolab-containerd-maven-" in argv[-1]:
            source = Path(argv[-2].removesuffix("/"))
            self.maven_receipt_seen = (source / "nanolab-receipt.json").is_file()
            artifact = source / "io/github/nanofaas/containerd-java/0.25.0"
            assert (artifact / "containerd-java-0.25.0.jar").is_file()
            assert not (source / "com").exists()
        if self.fail_playbook and argv[-1].endswith(self.fail_playbook):
            return _Result(return_code=1, stderr=f"{self.fail_playbook} failed")
        return _Result()


class RecordingOrchestrator:
    def __init__(self) -> None:
        # Any: the payload shape follows the kind — a command tuple for
        # "command", the VM name for "ensure" and "teardown".
        self.events: list[tuple[str, Any]] = []
        self.restrictions: list[tuple[object, tuple[int, ...], tuple[str, ...]]] = []
        self.shell = RecordingShell(self.events)
        self.ensure_result = _Result()

    def vm_exists(self, request):
        return False

    def ensure_running(self, request):
        target = request.name or request.host or ""
        self.events.append(("ensure", (request.lifecycle, target)))
        return self.ensure_result

    def connection_host(self, request):
        return request.host or f"{request.name}.internal"

    def teardown(self, request):
        self.events.append(("teardown", request.name or request.host or ""))
        return _Result()

    def ssh_endpoint(self, request):
        return "pve.example", 42022

    def ssh_private_key_path(self, request):
        return Path("/keys/provider")

    def restrict_inbound_sources(
        self, request, *, ports, source_cidrs, priority_base=1010
    ):
        self.restrictions.append((request.name, ports, source_cidrs))


def _playbooks(orchestrator: RecordingOrchestrator) -> list[str]:
    return [
        Path(command[-1]).name
        for kind, command in orchestrator.events
        if kind == "command" and command[0] == "ansible-playbook"
    ]


def _commands(orchestrator: RecordingOrchestrator) -> list[tuple[str, ...]]:
    return [command for kind, command in orchestrator.events if kind == "command"]


def _snapshot_repository(root: Path) -> Path:
    """Fill a Maven repository, and name its versions in the checkout beside it."""
    manifest = root.parent / "scripts/containerd/dependencies.env"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "CONTAINERD_JAVA_COORD=io.github.nanofaas:containerd-java:0.25.0\n"
        "CONTAINERD_JAVA_CNI_COORD=io.github.nanofaas:containerd-java-cni:0.25.0\n"
        "LIBCNI_JAVA_COORD=io.github.nanofaas:libcni-java:0.24.0\n"
    )
    for group, artifact, version in (
        ("io/github/nanofaas", "containerd-java", "0.25.0"),
        ("io/github/nanofaas", "containerd-java-cni", "0.25.0"),
        ("io/github/nanofaas", "libcni-java", "0.24.0"),
    ):
        folder = root / group / artifact / version
        folder.mkdir(parents=True)
        for suffix in ("jar", "pom"):
            (folder / f"{artifact}-{version}.{suffix}").write_text(artifact)
    return root


def test_multipass_k8s_provisioning_composes_lifecycle_and_bootstrap_tasks(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(
            workflow="validate", backend="k8s", functions=["word-stats-java"]
        ),
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert orchestrator.events[0] == ("ensure", ("multipass", "stack"))
    assert _playbooks(orchestrator) == [
        "provision-base.yml",
        "provision-k3s.yml",
        "ensure-registry.yml",
        "configure-k3s-registry.yml",
        "install-k6.yml",
    ]
    assert _commands(orchestrator)[-1][0] == "rsync"
    assert orchestrator.events[-1] == ("teardown", "stack")


@pytest.mark.parametrize(
    ("functions", "recipe_mode", "expected"),
    [
        (["word-stats-java", "word-stats-exec", "word-stats-python"], None, None),
        (["word-stats-go", "word-stats-javascript"], None, "go,javascript"),
        (["word-stats-rust"], None, "rust"),
        (["word-stats-java"], "rust", "rust"),
        (["word-stats-java"], "jvm", None),
    ],
)
@pytest.mark.parametrize("backend", ["k8s", "containerd"])
def test_the_machine_gets_only_the_tools_its_sdks_are_prepared_with(
    tmp_path: Path, monkeypatch, functions, recipe_mode, expected, backend
) -> None:
    """The catalog's prepare.py runs on the VM and failed without go, npm or cargo."""
    from nanolab.application.provisioning import sdk_tools

    catalog = tmp_path / "functions"
    catalog.mkdir()
    monkeypatch.setattr(
        "nanolab.application.provisioning.configured_functions_root", lambda: catalog
    )
    recipe = None
    if recipe_mode is not None:
        recipe = tmp_path / "recipe.yaml"
        recipe.write_text(f"controlPlane: {{build: {{mode: {recipe_mode}}}}}\n")
    scenario = ScenarioConfig(
        workflow="validate", backend=backend, functions=functions, recipeProfile=recipe
    )
    if recipe_mode == "rust" and backend == "containerd":
        # The Rust server generates its containerd client while it compiles.
        expected = "protoc,rust"

    assert ",".join(sdk_tools(scenario)) == (expected or "")


def test_containerd_provisioning_installs_rootless_runtime_without_k3s(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()
    maven = _snapshot_repository(tmp_path / "m2")
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "rootless-stack"}},
            "containerdMavenRepository": str(maven),
        }
    )

    with provision_environment(
        ScenarioConfig(
            workflow="validate", backend="containerd", functions=["word-stats-java"]
        ),
        environment,
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert _playbooks(orchestrator) == [
        "provision-base.yml",
        "provision-containerd-rootless.yml",
    ]
    commands = _commands(orchestrator)
    asset_root = bundled_assets_root()
    assert (asset_root / "containerd-rootless/provision.sh").is_file()
    assert (asset_root / "containerd-rootless/session.sh").is_file()
    assert (asset_root / "containerd-rootless/soak_collect.py").is_file()
    assert (asset_root / "containerd-rootless/source_verify.py").is_file()
    assert any(
        command[0] == "rsync"
        and str(asset_root) + "/" in command
        and "nanolab-assets" in command[-1]
        for command in commands
    )
    assert commands[-1][0] == "rsync"
    assert any("nanolab-containerd-maven-" in " ".join(command) for command in commands)
    assert orchestrator.shell.maven_receipt_seen
    assert orchestrator.events[-1] == ("teardown", "rootless-stack")


def test_containerd_provisioning_rejects_root_vm_user_before_creation(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "rootless-stack", "user": "root"}},
        }
    )

    with (
        pytest.raises(ValueError, match="unprivileged VM user"),
        provision_environment(
            ScenarioConfig(
                workflow="validate", backend="containerd", functions=["word-stats-java"]
            ),
            environment,
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pass

    assert orchestrator.events == []


def test_containerd_provisioning_rejects_non_disposable_external_host(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "external",
            "roles": {"stack": {"host": "shared.example", "user": "ubuntu"}},
        }
    )

    with (
        pytest.raises(ValueError, match="disposable Multipass VM"),
        provision_environment(
            ScenarioConfig(
                workflow="validate", backend="containerd", functions=["word-stats-java"]
            ),
            environment,
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pass

    assert orchestrator.events == []


def test_external_provisioning_without_factory_falls_back_to_orchestrator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    orchestrator = RecordingOrchestrator()
    # Patched where the fallback now lives: choosing the orchestrator for an
    # `external` lifecycle is sonata's decision, not nanolab's translation.
    monkeypatch.setattr(
        "nanolab.tasks.provisioning.providers.VmOrchestrator",
        lambda _repo_root: orchestrator,
    )

    with provision_environment(
        ScenarioConfig(workflow="cli", backend="k8s", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {"provider": "external", "roles": {"stack": {"host": "vm.example"}}}
        ),
        repo_root=tmp_path,
    ):
        pass

    assert orchestrator.events[0] == ("ensure", ("external", "vm.example"))
    assert all(kind != "teardown" for kind, _ in orchestrator.events)


def test_external_provisioning_reuses_ssh_host_without_teardown(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="cli", backend="k8s", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {"provider": "external", "roles": {"stack": {"host": "vm.example"}}}
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert orchestrator.events[0] == ("ensure", ("external", "vm.example"))
    assert all(kind != "teardown" for kind, _ in orchestrator.events)
    assert all("vm.example" in " ".join(command) for command in _commands(orchestrator))


@pytest.mark.parametrize("workflow", ["loadtest", "idle-reactivation"])
def test_loadtest_provisions_dedicated_load_generator_with_k6(
    tmp_path: Path, workflow: str
) -> None:
    orchestrator = RecordingOrchestrator()

    from tests.config.test_idle_reactivation import idle_scenario

    scenario = (
        ScenarioConfig.model_validate(idle_scenario())
        if workflow == "idle-reactivation"
        else ScenarioConfig(workflow="loadtest", functions=["word-stats-java"])
    )
    with provision_environment(
        scenario,
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {
                    "stack": {"name": "stack"},
                    "loadgen": {"name": "loadgen"},
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    ensures = [value for kind, value in orchestrator.events if kind == "ensure"]
    assert ensures == [("multipass", "stack"), ("multipass", "loadgen")]
    assert _playbooks(orchestrator)[-1] == "install-k6.yml"
    assert _commands(orchestrator)[-1][0] == "rsync"
    assert "loadgen.internal" in " ".join(_commands(orchestrator)[-1])
    teardowns = [value for kind, value in orchestrator.events if kind == "teardown"]
    assert teardowns == ["loadgen", "stack"]


def test_offload_loadtest_syncs_repository_to_cloud(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="offload-loadtest", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {
                    "stack": {"name": "stack"},
                    "cloud": {"name": "cloud"},
                    "loadgen": {"name": "loadgen"},
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert any(
        command[0] == "rsync" and "cloud.internal:/home/ubuntu/nanofaas/" in command[-1]
        for command in _commands(orchestrator)
    )


def test_arm_builder_role_is_ensured_torn_down_and_base_provisioned(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="loadtest", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "azure",
                "roles": {
                    "stack": {"name": "stack", "disk": "128G"},
                    "loadgen": {"name": "loadgen", "disk": "30G"},
                    "arm-builder": {"name": "arm", "disk": "64G"},
                },
                "azure": {"resource_group": "rg", "location": "westeurope"},
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    ensures = [value for kind, value in orchestrator.events if kind == "ensure"]
    assert ("azure", "arm") in ensures
    teardowns = [value for kind, value in orchestrator.events if kind == "teardown"]
    assert "arm" in teardowns
    # the arm builder gets base packages (docker + socat) but no k3s/registry
    arm_playbooks = [
        Path(command[-1]).name
        for kind, command in orchestrator.events
        if kind == "command"
        and command[0] == "ansible-playbook"
        and command[command.index("-i") + 1] == "arm.internal,"
    ]
    assert "provision-base.yml" in arm_playbooks
    assert "provision-k3s.yml" not in arm_playbooks


def test_post_ensure_verifier_runs_before_each_vm_bootstrap(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()

    def verify(role, request) -> None:
        orchestrator.events.append(("verify", (role, request.lifecycle, request.name)))

    with provision_environment(
        ScenarioConfig(workflow="loadtest", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {
                    "stack": {"name": "stack"},
                    "loadgen": {"name": "loadgen"},
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
        post_ensure_verifier=verify,
    ):
        pass

    stack_ensure = orchestrator.events.index(("ensure", ("multipass", "stack")))
    stack_verify = orchestrator.events.index(
        ("verify", ("stack", "multipass", "stack"))
    )
    first_command = next(
        index
        for index, event in enumerate(orchestrator.events)
        if event[0] == "command"
    )
    loadgen_ensure = orchestrator.events.index(("ensure", ("multipass", "loadgen")))
    loadgen_verify = orchestrator.events.index(
        ("verify", ("loadgen", "multipass", "loadgen"))
    )
    assert stack_ensure < loadgen_ensure < stack_verify < loadgen_verify < first_command


def test_second_pre_bootstrap_verifier_failure_cleans_up_without_commands(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()

    def verify(role, request) -> None:
        orchestrator.events.append(("verify", (role, request.name)))
        if role == "loadgen":
            raise RuntimeError("final ingress verification failed")

    with (
        pytest.raises(RuntimeError, match="final ingress verification failed"),
        provision_environment(
            ScenarioConfig(workflow="loadtest", functions=["word-stats-java"]),
            EnvironmentConfig.model_validate(
                {
                    "provider": "multipass",
                    "roles": {
                        "stack": {"name": "stack"},
                        "loadgen": {"name": "loadgen"},
                    },
                }
            ),
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
            post_ensure_verifier=verify,
        ),
    ):
        pass

    assert _commands(orchestrator) == []
    assert [value for kind, value in orchestrator.events if kind == "ensure"] == [
        ("multipass", "stack"),
        ("multipass", "loadgen"),
    ]
    assert [value for kind, value in orchestrator.events if kind == "teardown"] == [
        "loadgen",
        "stack",
    ]


def test_provisioning_stops_on_first_failed_bootstrap_task(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()
    orchestrator.shell.fail_playbook = "provision-k3s.yml"

    with (
        pytest.raises(RuntimeError, match=r"provision-k3s.yml failed"),
        provision_environment(
            ScenarioConfig(
                workflow="validate", backend="k8s", functions=["word-stats-java"]
            ),
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pass

    assert _playbooks(orchestrator) == ["provision-base.yml", "provision-k3s.yml"]
    assert not any(command[0] == "rsync" for command in _commands(orchestrator))
    assert orchestrator.events[-1] == ("teardown", "stack")


def test_provisioning_stops_when_vm_lifecycle_preflight_fails(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()
    orchestrator.ensure_result = _Result(return_code=255, stderr="SSH unavailable")

    with (
        pytest.raises(RuntimeError, match="SSH unavailable"),
        provision_environment(
            ScenarioConfig(
                workflow="cli", backend="k8s", functions=["word-stats-java"]
            ),
            EnvironmentConfig.model_validate(
                {"provider": "external", "roles": {"stack": {"host": "vm.example"}}}
            ),
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pass

    assert _commands(orchestrator) == []


def test_managed_vm_preflight_failure_still_triggers_teardown(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()
    orchestrator.ensure_result = _Result(return_code=255, stderr="SSH unavailable")

    with (
        pytest.raises(RuntimeError, match="SSH unavailable"),
        provision_environment(
            ScenarioConfig(
                workflow="cli", backend="k8s", functions=["word-stats-java"]
            ),
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pass

    assert orchestrator.events[-1] == ("teardown", "stack")


def test_azure_provisioning_uses_public_endpoint_and_provider_key(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="cli", backend="k8s", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "azure",
                "roles": {"stack": {}},
                "azure": {"resource_group": "rg", "location": "westeurope"},
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert orchestrator.events[0] == ("ensure", ("azure", "nanofaas-azure"))
    commands = _commands(orchestrator)
    ansible = commands[0]
    assert ansible[ansible.index("-i") + 1] == "nanofaas-azure.internal,"
    assert ansible[ansible.index("--private-key") + 1] == "/keys/provider"
    assert (
        commands[-1][-1]
        == "azureuser@nanofaas-azure.internal:/home/azureuser/nanofaas/"
    )
    assert orchestrator.events[-1] == ("teardown", "nanofaas-azure")


def test_azure_provisioning_restricts_nodeports_to_the_operator(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="cli", backend="k8s", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "azure",
                "roles": {"stack": {}},
                "azure": {
                    "resource_group": "rg",
                    "location": "westeurope",
                    "operator_source_cidr": "203.0.113.42/32",
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert orchestrator.restrictions == [
        ("nanofaas-azure", (30080, 30081, 30090), ("203.0.113.42/32",))
    ]


def test_proxmox_provisioning_retargets_bootstrap_to_ssh_nat(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PROXMOX_PASSWORD", "secret")
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="cli", backend="k8s", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "proxmox",
                "roles": {"stack": {}},
                "proxmox": {"host": "pve.example", "node": "pve1"},
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    assert orchestrator.events[0] == ("ensure", ("proxmox", "nanofaas-proxmox"))
    commands = _commands(orchestrator)
    ansible = commands[0]
    assert ansible[ansible.index("-i") + 1] == "pve.example,"
    assert ansible[ansible.index("ansible_port=42022") - 1] == "-e"
    assert "-p 42022" in commands[-1][commands[-1].index("-e") + 1]
    assert commands[-1][-1] == "ubuntu@pve.example:/home/ubuntu/nanofaas/"
    assert orchestrator.events[-1] == ("teardown", "nanofaas-proxmox")


def test_keep_preserves_managed_vm(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()

    with provision_environment(
        ScenarioConfig(workflow="cli", backend="k8s", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
        keep=True,
    ):
        pass

    assert all(kind != "teardown" for kind, _ in orchestrator.events)


def test_workflow_failure_still_destroys_managed_vm(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()

    with (
        pytest.raises(RuntimeError, match="workflow failed"),
        provision_environment(
            ScenarioConfig(
                workflow="cli", backend="k8s", functions=["word-stats-java"]
            ),
            EnvironmentConfig.model_validate(
                {"provider": "multipass", "roles": {"stack": {"name": "stack"}}}
            ),
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        raise RuntimeError("workflow failed")

    assert orchestrator.events[-1] == ("teardown", "stack")


def test_experiment_02_stack_has_docker_and_registry_but_no_k3s(
    tmp_path: Path,
) -> None:
    orchestrator = RecordingOrchestrator()
    scenario = ScenarioConfig.model_validate(
        yaml.safe_load(
            (
                discover_tool_root() / "scenarios" / "experiment-02-pilot.yaml"
            ).read_text()
        )
    )

    with provision_environment(
        scenario,
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {
                    "stack": {"name": "stack"},
                    "loadgen": {"name": "loadgen"},
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass

    playbooks = _playbooks(orchestrator)
    assert "provision-k3s.yml" not in playbooks
    assert "configure-k3s-registry.yml" not in playbooks
    assert playbooks[:2] == ["provision-base.yml", "ensure-registry.yml"]
    assert playbooks[-1] == "install-k6.yml"


def test_experiment_02_provisions_a_separate_faasd_role_without_docker(tmp_path):
    orchestrator = RecordingOrchestrator()
    scenario = ScenarioConfig.model_validate(
        yaml.safe_load(
            (
                discover_tool_root() / "scenarios" / "experiment-02-pilot.yaml"
            ).read_text()
        )
    )
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "azure",
            "roles": {role: {"name": role} for role in ("stack", "loadgen", "faasd")},
            "azure": {"resource_group": "test-rg", "location": "westeurope"},
        }
    )
    with provision_environment(
        scenario,
        environment,
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
        keep=True,
    ):
        pass
    assert ("ensure", ("azure", "faasd")) in orchestrator.events
    assert not any("faasd.internal," in argv for argv in _commands(orchestrator))


def test_offload_without_loadgen_installs_k6_on_edge(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()
    with provision_environment(
        ScenarioConfig(workflow="offload-loadtest", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "multipass",
                "roles": {
                    "stack": {"name": "edge"},
                    "cloud": {"name": "cloud"},
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass
    k6 = [
        command
        for command in _commands(orchestrator)
        if command[-1].endswith("install-k6.yml")
    ]
    assert len(k6) == 1
    assert "edge.internal" in " ".join(k6[0])


@pytest.mark.parametrize("operator", ["203.0.113.42/32", None])
def test_azure_offload_limits_cloud_ingress_to_operator_edge_and_loadgen(
    tmp_path: Path, operator: str | None
) -> None:
    class AzureOrchestrator(RecordingOrchestrator):
        def connection_host(self, request):
            return {"edge": "10.0.0.4", "cloud": "10.0.0.5", "loadgen": "10.0.0.6"}[
                request.name
            ]

        def exec_argv(self, request, argv):
            return _Result(stdout="203.0.113.42")

        def ensure_running(self, request):
            assert request.azure_open_ports is None
            return super().ensure_running(request)

    orchestrator = AzureOrchestrator()
    with provision_environment(
        ScenarioConfig(workflow="offload-loadtest", functions=["word-stats-java"]),
        EnvironmentConfig.model_validate(
            {
                "provider": "azure",
                "roles": {
                    "stack": {"name": "edge"},
                    "cloud": {"name": "cloud"},
                    "loadgen": {"name": "loadgen"},
                },
                "azure": {
                    "resource_group": "rg",
                    "location": "westeurope",
                    "operator_source_cidr": operator,
                },
            }
        ),
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass
    cloud = [rule for rule in orchestrator.restrictions if rule[0] == "cloud"]
    assert len(cloud) == 1
    assert cloud[0][1] == (30080, 30081, 30090)
    assert set(cloud[0][2]) == {"203.0.113.42/32", "10.0.0.4/32", "10.0.0.6/32"}


@pytest.mark.parametrize("source", ["0.0.0.0/0", "::/0", "*", "Internet"])
def test_secure_endpoints_never_open_unrestricted_sources(source: str) -> None:
    from nanolab.release.environment import secure_release_endpoints
    from nanolab.tasks.vm.models import VmRequest

    environment = EnvironmentConfig.model_validate(
        {
            "provider": "azure",
            "roles": {"stack": {}},
            "azure": {
                "resource_group": "rg",
                "location": "westeurope",
                "operator_source_cidr": source,
            },
        }
    )
    provider = RecordingOrchestrator()
    with pytest.raises(ValueError, match=r"restricted network|does not appear"):
        secure_release_endpoints(
            environment, provider, VmRequest(lifecycle="azure", name="edge"), None
        )
    assert provider.restrictions == []


def test_hybrid_provisions_cloud_with_azure_and_uses_dgx_nat_ingress(
    monkeypatch, tmp_path: Path
) -> None:
    class CloudProvider(RecordingOrchestrator):
        def connection_host(self, request):
            return "20.30.40.50"

        def exec_argv(self, request, argv):
            return _Result(stdout="203.0.113.42")

    local = RecordingOrchestrator()
    cloud = CloudProvider()
    monkeypatch.setattr(
        "nanolab.application.provisioning.command_provider_for",
        lambda request, root: cloud,
        raising=False,
    )
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {
                "stack": {"name": "edge"},
                "loadgen": {"name": "loadgen"},
                "cloud": {"name": "cloud", "provider": "azure"},
            },
            "azure": {
                "resource_group": "rg",
                "location": "westeurope",
                "priority": "Spot",
            },
        }
    )
    with provision_environment(
        ScenarioConfig(workflow="offload-loadtest", functions=["word-stats-java"]),
        environment,
        repo_root=tmp_path,
        orchestrator_factory=lambda _: local,
    ):
        pass
    assert [payload for kind, payload in local.events if kind == "ensure"] == [
        ("multipass", "edge"),
        ("multipass", "loadgen"),
    ]
    assert [payload for kind, payload in cloud.events if kind == "ensure"] == [
        ("azure", "cloud")
    ]
    assert cloud.restrictions == [
        ("cloud", (30080, 30081, 30090), ("203.0.113.42/32",))
    ]
    assert not local.restrictions
    assert any(
        "azureuser@20.30.40.50:" in " ".join(command) for command in _commands(cloud)
    )
    assert [payload for kind, payload in cloud.events if kind == "teardown"] == [
        "cloud"
    ]


def test_experiment_topology_is_rejected_before_provider_creation(
    tmp_path: Path,
) -> None:
    from tests.config.test_offload_experiment import scenario

    created = []

    def factory(root):
        created.append(root)
        return RecordingOrchestrator()

    with (
        pytest.raises(ValueError, match="three distinct remote roles"),
        provision_environment(
            ScenarioConfig.model_validate(scenario()),
            EnvironmentConfig.model_validate(
                {
                    "provider": "multipass",
                    "roles": {
                        "stack": {"name": "edge"},
                        "cloud": {"name": "cloud"},
                    },
                }
            ),
            repo_root=tmp_path,
            orchestrator_factory=factory,
        ),
    ):
        pass
    assert created == []


@pytest.mark.parametrize(
    "roles",
    [
        {"stack": {"name": "nanofaas-stack"}},
        {"stack": {"name": "same"}, "cloud": {"name": "SAME"}},
        {"stack": {"name": "edge"}, "cloud": {}},
    ],
)
def test_offload_loadtest_needs_distinct_edge_and_cloud_before_creation(
    tmp_path: Path, roles: dict[str, dict[str, str]]
) -> None:
    orchestrator = RecordingOrchestrator()

    with (
        pytest.raises(ValueError, match="distinct edge and cloud"),
        provision_environment(
            ScenarioConfig(
                workflow="offload-loadtest",
                backend="k8s",
                functions=["word-stats-java"],
            ),
            EnvironmentConfig.model_validate({"provider": "multipass", "roles": roles}),
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pass

    assert orchestrator.events == []


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize(
    ("bom", "plugin", "reason"),
    [
        ("0.1.11", "0.1.11", "Maven delegation"),
        ("0.1.12", "0.1.11", "plugin version"),
        ("0.1.12", "0.1.12", r"0\.26\.0"),
    ],
)
def test_containerd_platform_does_not_send_historical_maven_cache(
    tmp_path, monkeypatch, bom, plugin, reason, split
):
    from nanolab.application import provisioning
    from nanolab.workspace.paths import discover_tool_root

    orchestrator = RecordingOrchestrator()
    environment = EnvironmentConfig.model_validate(
        {
            "provider": "multipass",
            "roles": {"stack": {"name": "rootless-stack"}},
            "containerdMavenRepository": str(_snapshot_repository(tmp_path / "m2")),
        }
    )
    config = ScenarioConfig(
        workflow="validate",
        backend="containerd",
        functions=["word-stats-java"],
        recipeProfile=discover_tool_root() / "recipes/validate-containerd-jvm.yaml",
    )
    platform = tmp_path / "platform" if split else tmp_path
    platform.mkdir(exist_ok=True)
    if split:
        (tmp_path / "catalog.yaml").touch()
        monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", str(tmp_path))
        monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(platform))
    (platform / "bom.yaml").write_text(f"pluginVersion: {bom}\n")
    (platform / "gradle.properties").write_text(f"nanofaasPluginVersion={plugin}\n")
    monkeypatch.setattr(
        provisioning,
        "platform_coordinates",
        lambda _: (("io/github/nanofaas", "containerd-java", "0.26.0"),),
        raising=False,
    )
    with (
        pytest.raises(ValueError, match=reason),
        provision_environment(
            config,
            environment,
            repo_root=tmp_path,
            orchestrator_factory=lambda _: orchestrator,
        ),
    ):
        pytest.fail("the platform tried to start with stale dependencies")
    assert not orchestrator.events


def test_containerd_rust_recipe_skips_java_provider_repository(tmp_path: Path) -> None:
    orchestrator = RecordingOrchestrator()
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "rootless-stack"}}}
    )
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("schemaVersion: 3\ncontrolPlane: {build: {mode: rust}}\n")
    scenario = ScenarioConfig(
        workflow="validate",
        backend="containerd",
        functions=["word-stats-java"],
        recipeProfile=recipe,
    )
    with provision_environment(
        scenario,
        environment,
        repo_root=tmp_path,
        orchestrator_factory=lambda _: orchestrator,
    ):
        pass
    assert "provision-containerd-rootless.yml" in _playbooks(orchestrator)
    assert not any(
        "nanolab-containerd-maven-" in " ".join(command)
        for command in _commands(orchestrator)
    )


def test_the_rust_toolchain_brings_the_linker_of_a_server_build():
    """Rustup alone has no `cc`; the Go package used to install one by chance."""
    from nanolab.tasks.components.bootstrap import bundled_ansible_root

    book = bundled_ansible_root() / "playbooks/install-sdk-tools.yml"
    tasks = yaml.safe_load(book.read_text())[0]["tasks"]
    packages = {
        name
        for task in tasks
        if "'rust' in" in str(task.get("when"))
        for name in task.get("ansible.builtin.apt", {}).get("name", [])
    }
    assert packages == {"rustup", "gcc", "libc6-dev"}
