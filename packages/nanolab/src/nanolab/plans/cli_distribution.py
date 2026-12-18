"""Local CLI contract using previously assembled platform artifacts."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from sonata_engine import Workflow
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor

from nanolab.plans import _local_control_plane as local
from nanolab.tasks.cli import (
    RUNTIME_CONFIG_NAMESPACE,
    CliFunction,
    CliWorkflowRequest,
    add_cli_contract,
)
from nanolab.tasks.control_plane_process import control_plane_process
from nanolab.tasks.distribution import (
    host_target,
    profile_revision,
    select_inputs,
    stage_inputs,
)
from nanolab.workspace.paths import discover_tool_root, operator_workspace_root
from nanolab.workspace.recipe import tracked_state


def build_distribution_plan(
    root: Path,
    report: Path,
    reference: Path | None,
    bindings: RoleBindings,
    run_dir: Path | None,
) -> Workflow:
    """Bind the same function and CLI contract to either verified server."""
    selected = select_inputs(root, report, reference, target=host_target())
    if (root / "platform-revision").exists():
        revision, patch = profile_revision(root), b""
    else:
        revision, patch = tracked_state(root)
    if patch or (selected.primary.source or {}).get("revision") != revision:
        raise ValueError("Distribution must match the clean platform revision")
    parent = run_dir or operator_workspace_root() / "runs"
    work = parent.resolve() / f"cli-distribution-{uuid4().hex}"
    stage = stage_inputs(selected, work)
    catalog = f"--nanofaas.registry.path={work / 'functions.json'}"
    admin = "--nanofaas.admin.runtime-config.enabled=true"
    if selected.primary.control_plane().sdk == "java":
        argv = (
            "java",
            "-jar",
            str(work / "control-plane/app.jar"),
            f"--server.port={local.API_PORT}",
            f"--management.server.port={local.MANAGEMENT_PORT}",
            "--nanofaas.deployment.default-backend=container-local",
            "--nanofaas.container-local.runtime-adapter=docker",
            "--nanofaas.container-local.bind-host=127.0.0.1",
            admin,
            catalog,
        )
    else:
        argv = (
            str(work / "control-plane/nanofaas-control-plane"),
            f"--listen=127.0.0.1:{local.API_PORT}",
            f"--management-listen=127.0.0.1:{local.MANAGEMENT_PORT}",
            admin,
            catalog,
        )
    plane = replace(
        control_plane_process(
            title="Acquire local control plane", argv=argv, cwd=work, ready=local.ready
        ),
        requires=(stage,),
    )
    payload = discover_tool_root() / "scenarios/payloads/word-stats-sample.json"
    function = CliFunction(
        name="word-stats-java",
        image=selected.image,
        payload=json.dumps(json.loads(payload.read_text()), separators=(",", ":")),
    )
    binary = "cli/bin/nanofaas-cli" if selected.java_cli else "cli/nanofaas"
    request = CliWorkflowRequest(
        functions=(function,),
        endpoint=local.ENDPOINT,
        binary=str(work / binary),
        runtime_config_namespace=RUNTIME_CONFIG_NAMESPACE,
    )
    workflow = Workflow(workflow_id="cli")
    add_cli_contract(
        workflow,
        request,
        executor=RoleBoundCommandTaskExecutor(bindings),
        cwd=work,
        requires=(plane,),
        function_requires=(plane,),
    )
    return workflow
