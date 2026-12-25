from __future__ import annotations

from pathlib import Path

from nanolab.tasks.components import bootstrap as bs
from nanolab.tasks.components.context import ScenarioExecutionContext
from nanolab.tasks.components.operations import (
    RemoteCommandOperation,
    ScenarioOperation,
)
from nanolab.tasks.vm.models import VmLifecycle, VmRequest


def _ctx(
    *,
    lifecycle: VmLifecycle = "external",
    host: str | None = "vm.test",
    hpa_scale_to_zero: bool = False,
) -> ScenarioExecutionContext:
    return ScenarioExecutionContext(
        repo_root=Path("/repo"),
        scenario_name="k3s-junit-curl",
        runtime="java",
        namespace="nf",
        local_registry="localhost:5000",
        resolved_scenario=None,
        vm_request=VmRequest(
            lifecycle=lifecycle,
            name="nanofaas-e2e",
            user="ubuntu",
            host=host,
            hpa_scale_to_zero=hpa_scale_to_zero,
        ),
        cleanup_vm=True,
        assets_root=Path("/nanolab/assets"),
    )


def _remote(operation: ScenarioOperation) -> RemoteCommandOperation:
    assert isinstance(operation, RemoteCommandOperation)
    return operation


def test_provision_base_uses_ops_ansible_playbook_path() -> None:
    ops = bs.plan_vm_provision_base(_ctx())
    rendered = " ".join(str(a) for a in _remote(ops[0]).argv)
    assert "infra/ansible_assets/playbooks/" in rendered
    assert "provision-base" in rendered


def test_provision_base_sets_ansible_config_env() -> None:
    ops = bs.plan_vm_provision_base(_ctx())
    env = dict(_remote(ops[0]).env)
    assert any("infra/ansible_assets/ansible.cfg" in str(v) for v in env.values())


def test_provision_base_can_skip_uv() -> None:
    operation = _remote(bs.plan_vm_provision_base(_ctx(), install_uv=False)[0])

    assert "install_uv=false" in operation.argv


def test_sdk_tools_use_the_node_release_the_catalog_was_locked_with(tmp_path) -> None:
    (tmp_path / ".node-version").write_text("24.22.3\n")

    (operation,) = bs.plan_sdk_tools_install(_ctx(), ("go", "javascript"), tmp_path)

    argv = _remote(operation).argv
    assert "sdk_tools=go,javascript" in argv
    assert "node_version=24.22.3" in argv
    assert argv[-1].endswith("playbooks/install-sdk-tools.yml")
    assert Path(argv[-1]).is_file()


def test_k3s_install_planner_runs() -> None:
    assert len(bs.plan_k3s_install(_ctx())) >= 1


def test_k3s_install_passes_the_scale_to_zero_feature_gate() -> None:
    operation = _remote(bs.plan_k3s_install(_ctx(hpa_scale_to_zero=True))[0])

    assert "hpa_scale_to_zero=true" in operation.argv


def test_retarget_bootstrap_ansible_uses_endpoint_port_and_key() -> None:
    context = _ctx(lifecycle="proxmox", host=None)
    operation = _remote(bs.plan_vm_provision_base(context)[0])

    retargeted = bs.retarget_bootstrap_operation(
        operation,
        context=context,
        host="pve.example",
        port=42022,
        private_key=Path("/keys/id_ed25519"),
    )

    assert isinstance(retargeted, RemoteCommandOperation)
    argv = list(retargeted.argv)
    assert argv[argv.index("-i") + 1] == "pve.example,"
    assert argv[argv.index("ansible_port=42022") - 1] == "-e"
    assert argv[argv.index("--private-key") + 1] == "/keys/id_ed25519"


def test_retarget_bootstrap_repo_sync_uses_endpoint_port_and_key() -> None:
    context = _ctx(lifecycle="proxmox", host=None)
    operation = _remote(bs.plan_repo_sync_to_vm(context)[0])

    retargeted = bs.retarget_bootstrap_operation(
        operation,
        context=context,
        host="pve.example",
        port=42022,
        private_key=Path("/keys/id_ed25519"),
    )

    assert isinstance(retargeted, RemoteCommandOperation)
    argv = list(retargeted.argv)
    assert argv[0] == "rsync"
    assert (
        "ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
        "-p 42022 -i /keys/id_ed25519" in argv
    )
    assert argv[-1] == "ubuntu@pve.example:/home/ubuntu/nanofaas/"


def test_retarget_maven_sync_preserves_paths_and_ssh_endpoint() -> None:
    context = _ctx(lifecycle="proxmox", host=None)
    source = Path("/isolated/filtered-maven")
    destination = Path("/home/ubuntu/nanolab-containerd-maven-run123")
    operation = _remote(
        bs.plan_containerd_maven_sync_to_vm(
            context, source=source, destination=destination
        )[0]
    )

    retargeted = bs.retarget_bootstrap_operation(
        operation,
        context=context,
        host="pve.example",
        port=42022,
        private_key=Path("/keys/id_ed25519"),
    )

    assert retargeted.argv[-2] == f"{source}/"
    assert retargeted.argv[-1] == f"ubuntu@pve.example:{destination}/"
    assert (
        "-p 42022 -i /keys/id_ed25519"
        in retargeted.argv[retargeted.argv.index("-e") + 1]
    )


def test_assets_sync_stages_the_nanolab_assets_dir() -> None:
    argv = list(_remote(bs.plan_assets_sync_to_vm(_ctx())[0]).argv)

    assert argv[0] == "rsync"
    assert argv[-2] == "/nanolab/assets/"
    assert argv[-1] == "ubuntu@vm.test:/home/ubuntu/nanolab-assets/"


def test_retarget_bootstrap_assets_sync_uses_endpoint_and_assets_root() -> None:
    context = _ctx(lifecycle="azure", host=None)
    operation = _remote(bs.plan_assets_sync_to_vm(context)[0])

    retargeted = bs.retarget_bootstrap_operation(
        operation,
        context=context,
        host="20.30.40.50",
        private_key=Path("/keys/azure"),
    )

    assert retargeted.argv[-2] == "/nanolab/assets/"
    assert retargeted.argv[-1] == "ubuntu@20.30.40.50:/home/ubuntu/nanolab-assets/"


def test_retarget_bootstrap_azure_uses_default_ssh_port() -> None:
    context = _ctx(lifecycle="azure", host=None)
    operation = _remote(bs.plan_repo_sync_to_vm(context)[0])

    retargeted = bs.retarget_bootstrap_operation(
        operation,
        context=context,
        host="20.30.40.50",
        private_key=Path("/keys/azure"),
    )

    ssh_command = list(retargeted.argv)[-3]
    assert " -p " not in ssh_command
    assert "-i /keys/azure" in ssh_command
    assert retargeted.argv[-1] == "ubuntu@20.30.40.50:/home/ubuntu/nanofaas/"


def test_existing_bootstrap_operations_unchanged() -> None:
    operation = _remote(
        bs.plan_vm_provision_base(_ctx(), discover_private_key=False)[0]
    )
    root = bs.bundled_ansible_root()
    assert operation.argv == (
        "ansible-playbook", "-i", "vm.test,", "-u", "ubuntu",
        "-e", "install_helm=true", "-e", "install_build_tools=true",
        "-e", "install_uv=false",
        "-e", "helm_version=3.16.4", "-e", "vm_user=ubuntu",
        str(root / "playbooks" / "provision-base.yml"),
    )  # fmt: skip
    assert dict(operation.env) == {"ANSIBLE_CONFIG": str(root / "ansible.cfg")}


def test_ansible_operation_merges_env_over_the_config() -> None:
    operation = bs.ansible_operation(
        context=_ctx(),
        operation_id="x",
        summary="x",
        playbook=Path("/p.yml"),
        extra_vars={},
        discover_private_key=False,
        env={"ANSIBLE_COLLECTIONS_PATH": "/c"},
    )
    assert operation.argv[-1] == "/p.yml"
    assert set(operation.env) == {"ANSIBLE_CONFIG", "ANSIBLE_COLLECTIONS_PATH"}


def test_runtime_profile_excludes_guest_build_tools():
    from nanolab.tasks.components.bootstrap import base_provision_vars

    runtime = base_provision_vars("ubuntu", runtime_only=True)
    assert runtime["install_build_tools"] == "false"
    assert runtime["install_helm"] == "false"
    assert runtime["install_uv"] == "false"
    legacy = base_provision_vars("builder")
    assert legacy["install_build_tools"] == "true"
    assert legacy["install_helm"] == "true"


def test_rootless_sync_isolated_from_java_and_tooling(tmp_path, monkeypatch):
    from nanolab.application.provisioning import _stack_operations
    from nanolab.config import ScenarioConfig

    monkeypatch.delenv("NANOFAAS_FUNCTIONS_ROOT", raising=False)
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(tmp_path))
    assets = tmp_path / "deploy/containerd-rootless"
    assets.mkdir(parents=True)
    (assets / "nanofaas.service").touch()
    (assets / "start-control-plane.sh").touch(mode=0o755)
    scenario = ScenarioConfig(
        workflow="validate", backend="containerd", functions=["word-stats-java"]
    )
    context = _ctx()
    steps = _stack_operations(scenario, context, dedicated_loadgen=False)
    ids = [op.operation_id for op in steps]
    assert (
        ids.index("vm.provision_containerd_rootless")
        < ids.index("containerd.launcher.sync_to_vm")
        < ids.index("repo.sync_to_vm")
    )
    sync = steps[ids.index("containerd.launcher.sync_to_vm")]
    assert sync.argv[-2:] == (
        f"{assets}/",
        "ubuntu@vm.test:/home/ubuntu/nanolab-platform/deploy/containerd-rootless/",
    )
    retargeted = bs.retarget_bootstrap_operation(
        sync, context=context, host="other", port=2222
    )
    assert retargeted.argv[-2:] == (
        f"{assets}/",
        "ubuntu@other:/home/ubuntu/nanolab-platform/deploy/containerd-rootless/",
    )
    monkeypatch.delenv("NANOFAAS_PLATFORM_ROOT")
    assert bs.plan_containerd_launcher_sync_to_vm(context) == ()


def test_the_chart_of_a_separate_platform_checkout_reaches_the_vm(
    tmp_path, monkeypatch
):
    """The server's checkout has no chart since the platform became its own one."""
    from nanolab.application.provisioning import _stack_operations
    from nanolab.config import ScenarioConfig

    monkeypatch.delenv("NANOFAAS_FUNCTIONS_ROOT", raising=False)
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(tmp_path))
    context = _ctx()
    scenario = ScenarioConfig(
        workflow="validate", backend="k8s", functions=["word-stats-java"]
    )
    chart = "/home/ubuntu/nanolab-helm"

    steps = {
        op.operation_id: op
        for op in _stack_operations(scenario, context, dedicated_loadgen=False)
    }
    sync = steps["platform.chart.sync_to_vm"]
    assert sync.argv[-2:] == (f"{tmp_path}/deploy/helm/", f"ubuntu@vm.test:{chart}/")
    moved = bs.retarget_bootstrap_operation(
        sync, context=context, host="other", port=2222
    )
    assert moved.argv[-2:] == (f"{tmp_path}/deploy/helm/", f"ubuntu@other:{chart}/")
    assert (
        bs.platform_chart(context.vm_request, context.repo_root) == f"{chart}/nanofaas"
    )

    # One checkout holds both: the synced repository already carries the chart.
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(context.repo_root))
    assert bs.plan_chart_sync_to_vm(context) == ()
    assert (
        bs.platform_chart(context.vm_request, context.repo_root)
        == "/home/ubuntu/nanofaas/deploy/helm/nanofaas"
    )
