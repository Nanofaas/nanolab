"""Reproducible two-VM Azure Spot workflow using NanoLab's existing VM provider."""

import hashlib
import json
import re
import secrets
import shutil
import tarfile
import time
from dataclasses import asdict, replace
from importlib import metadata
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from sonata_engine import Workflow

from nanolab.application.vm_provider import (
    provider_for_environment,
    vm_request_for_role,
)
from nanolab.calibration.runner import command, write_json
from nanolab.calibration.rust import RustCalibrationConfig
from nanolab.calibration.rust_workload import prepare_rust_workload
from nanolab.config.environment import EnvironmentConfig
from nanolab.core.control_plane import find_control_plane_project
from nanolab.release.environment import resolve_operator_source
from nanolab.tasks.provisioning.resources import provisioned_vm
from nanolab.tasks.resource_tasks import call, release_call
from nanolab.tasks.vm.models import vm_remote_home


def require_pair(environment: EnvironmentConfig) -> None:
    """Reject ambiguous ownership and images before spending cloud resources."""
    azure = environment.azure
    if environment.provider != "azure" or azure is None or azure.priority != "Spot":
        raise ValueError("calibration requires Azure Spot")
    if set(environment.roles) != {"stack", "loadgen"}:
        raise ValueError("calibration requires exactly stack and loadgen roles")
    names = [target.name for target in environment.roles.values()]
    if len(set(names)) != 2 or any(
        target.host for target in environment.roles.values()
    ):
        raise ValueError("calibration requires distinct, newly managed VMs")
    if any(not name or not re.fullmatch(r"[a-zA-Z0-9-]{1,50}", name) for name in names):
        raise ValueError("VM names must be bounded alphanumeric identifiers")
    if (
        any(
            not urn or urn.endswith(":latest")
            for urn in (azure.image_urn, azure.image_for_role("loadgen"))
        )
        or not azure.ssh_key_path
    ):
        raise ValueError("calibration requires a pinned image and an existing SSH key")


def run_azure(
    config: RustCalibrationConfig,
    environment: EnvironmentConfig,
    run_dir: Path,
    root: Path,
    *,
    functions_root: Path | None = None,
) -> None:
    """Own a pair, preserve raw evidence, and compensate only these new VMs."""
    require_pair(environment)
    azure = environment.azure
    assert azure is not None  # nosec B101: validated above
    if run_dir.exists():
        raise ValueError("refusing to overwrite an existing run directory")
    legacy = "functions/rust/one-shot-workload/Dockerfile"
    workload = run_dir / "rust-workload.tar" if functions_root is not None else None
    revisions = {}
    with TemporaryDirectory() as work:
        staged = Path(work) / "rust-workload.tar"
        if functions_root is not None:
            revisions = prepare_rust_workload(functions_root, staged)
        elif not (root / legacy).is_file():
            raise ValueError(
                "Missing Rust workloads. Supply --functions-root for a separate catalog"
            )
        existing = json.loads(
            command(
                "az",
                "vm",
                "list",
                "-g",
                azure.resource_group,
                "--query",
                "[].name",
                "-o",
                "json",
            )
        )
        if set(existing) & {target.name for target in environment.roles.values()}:
            raise ValueError("refusing to adopt or delete an existing Azure VM")
        run_dir.mkdir(parents=True)
        if workload is not None:
            shutil.move(staged, workload)
    write_json(run_dir / "protocol.json", config.model_dump())
    write_json(run_dir / "environment.json", environment.model_dump(mode="json"))
    commit = command("git", "-C", str(root), "rev-parse", "HEAD")
    archive = run_dir / "nanofaas-source.tar"
    command(
        "git", "-C", str(root), "archive", "--format=tar", "-o", str(archive), commit
    )
    # The remote build gets HEAD, even when the operator's checkout is dirty.
    with tarfile.open(archive) as source:
        members = {member.name for member in source if member.isfile()}
    project = find_control_plane_project(lambda path: str(path) in members)
    package = run_dir / "nanolab-source.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        tar.add(
            str(files("nanolab")),
            arcname="nanolab",
            filter=lambda item: None if "__pycache__" in item.name else item,
        )
    dependencies = [
        f"{name}=={metadata.version(name)}" for name in ("httpx", "pydantic", "PyYAML")
    ]
    digests = {}
    for artifact in (archive, package, workload):
        if artifact is not None:
            with artifact.open("rb") as stream:
                digests[artifact.name] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    write_json(
        run_dir / "provenance.json",
        {
            "nanofaas_commit": commit,
            "source_mode": "git archive HEAD; working-tree changes excluded",
            "dependencies": dependencies,
            **revisions,
            "sha256": digests,
        },
    )
    token = run_dir / ".loadgen-token"
    token.write_text(secrets.token_urlsafe(32))
    token.chmod(0o600)
    provider = provider_for_environment(environment, root)
    requests = {
        role: vm_request_for_role(environment, role) for role in ("stack", "loadgen")
    }
    requests = {
        role: request.model_copy(update={"azure_eviction_policy": "Deallocate"})
        for role, request in requests.items()
    }
    stages = {
        role: vm_remote_home(request) + "/.nanolab-calibration"
        for role, request in requests.items()
    }
    preserve_roles = set()
    workflow = Workflow("concurrency-cpu-rust-azure")
    resources = {}
    for role, request in requests.items():
        resource = provisioned_vm(
            title=f"Acquire calibration {role}", request=request, provider=provider
        )
        original_release = resource.release

        def release(inputs, _value, role=role, original=original_release):
            if role in preserve_roles:
                command(
                    "az",
                    "vm",
                    "deallocate",
                    "--resource-group",
                    azure.resource_group,
                    "--name",
                    cast(str, requests[role].name),
                    "--no-wait",
                )
                raise RuntimeError(
                    f"{role} retained because result retrieval failed; "
                    "see retrieval-failure.json"
                )
            original.run(inputs)

        resources[role] = replace(
            resource, release=release_call(f"Delete calibration {role}", release)
        )

    def remote(role, *argv):
        result = provider.exec_argv(requests[role], list(argv))
        if result.return_code:
            raise RuntimeError(f"{role}: {result.stderr or result.stdout}")
        return result.stdout.strip()

    def upload(role: str, source: Path, name: str) -> str:
        destination = stages[role] + "/" + name
        result = provider.transfer_to(
            requests[role], source=source, destination=destination
        )
        if result.return_code:
            raise RuntimeError(f"Upload to {role} failed for {name}")
        return destination

    def retrieve(role: str):
        members = ("results", "driver.log") if role == "stack" else ("loadgen-results",)
        remote(
            role,
            "sudo",
            "tar",
            "-czf",
            stages[role] + "/results.tar.gz",
            "-C",
            "/opt/nanolab",
            *members,
        )
        destination = run_dir / f"{role}-results.tar.gz"
        result = provider.transfer_from(
            requests[role],
            source=stages[role] + "/results.tar.gz",
            destination=destination,
        )
        if result.return_code:
            raise RuntimeError(result.stderr)
        with tarfile.open(destination) as tar:
            tar.extractall(run_dir, filter="data")

    def collect(_inputs):
        hosts = {
            role: provider.connection_host(request)
            for role, request in requests.items()
        }
        operator = resolve_operator_source(provider, requests["stack"])
        for request in requests.values():
            # The SDK's priority-1001 SSH rule otherwise overrides a new Port22 rule.
            stored = json.loads(
                command(
                    "az",
                    "network",
                    "nsg",
                    "rule",
                    "update",
                    "--resource-group",
                    azure.resource_group,
                    "--nsg-name",
                    cast(str, request.name) + "-nsg",
                    "--name",
                    "SSH",
                    "--source-address-prefixes",
                    operator,
                    "--query",
                    "sourceAddressPrefixes || [sourceAddressPrefix]",
                    "-o",
                    "json",
                )
            )
            if stored != [operator]:
                raise RuntimeError("Azure did not retain the bounded SSH source")
        provider.restrict_inbound_sources(
            requests["stack"],
            ports=(8080,),
            source_cidrs=(hosts["loadgen"] + "/32",),
            priority_base=1020,
        )
        provider.restrict_inbound_sources(
            requests["loadgen"],
            ports=(8090,),
            source_cidrs=(hosts["stack"] + "/32",),
            priority_base=1020,
        )
        write_json(
            run_dir / "vm-facts.json",
            {
                role: {
                    "host": hosts[role],
                    **asdict(provider.release_vm_facts(request)),
                }
                for role, request in requests.items()
            },
        )
        for role in requests:
            print(f"Bootstrap {role} {hosts[role]}", flush=True)
            remote(role, "sudo", "cloud-init", "status", "--wait")
            remote(role, "sudo", "apt-get", "update", "-q")
            remote(
                role,
                "sudo",
                "env",
                "DEBIAN_FRONTEND=noninteractive",
                "apt-get",
                "install",
                "-y",
                "python3-venv",
                "docker.io",
            )
            remote(role, "sudo", "mkdir", "-p", "/opt/nanolab")
            remote(role, "install", "-d", "-m", "700", stages[role])
            upload(role, package, package.name)
            upload(role, token, "token")
            remote(
                role,
                "sudo",
                "tar",
                "-xzf",
                stages[role] + "/nanolab-source.tar.gz",
                "-C",
                "/opt/nanolab",
            )
            remote(role, "sudo", "python3", "-m", "venv", "/opt/nanolab/venv")
            remote(role, "sudo", "/opt/nanolab/venv/bin/pip", "install", *dependencies)
            (run_dir / f"{role}-lscpu.txt").write_text(remote(role, "lscpu"))
        upload("stack", archive, archive.name)
        upload("stack", run_dir / "protocol.json", "protocol.json")
        server = "/opt/nanofaas"
        remote("stack", "sudo", "mkdir", "-p", server)
        remote(
            "stack",
            "sudo",
            "tar",
            "-xf",
            stages["stack"] + "/" + archive.name,
            "-C",
            server,
        )
        rust_context, rust_dockerfile = server, legacy
        if workload is not None:
            path = upload("stack", workload, workload.name)
            digest = remote("stack", "sha256sum", "--", path).partition(" ")[0]
            if digest != digests[workload.name]:
                raise RuntimeError("Rust workload SHA-256 mismatch on stack")
            rust_context, rust_dockerfile = "/opt/nanofaas-workload", "Dockerfile"
            remote("stack", "sudo", "mkdir", "-p", rust_context)
            remote("stack", "sudo", "tar", "-xf", path, "-C", rust_context)
        for name, context, dockerfile, args in (
            (
                "cp",
                server,
                str(project / "Dockerfile.from-source"),
                [
                    "--build-arg",
                    "NANOFAAS_CONTROL_PLANE_MODULES=sync-queue,autoscaler,container-deployment-provider,build-metadata",
                    "--build-arg",
                    "NANOFAAS_BUILD_REVISION=" + commit,
                ],
            ),
            ("rust", rust_context, rust_dockerfile, []),
        ):
            print(f"Build native Azure image: {name}", flush=True)
            result = provider.exec_argv(
                requests["stack"],
                [
                    "sudo",
                    "docker",
                    "build",
                    *args,
                    "-t",
                    "nanolab-calibration-" + name,
                    "-f",
                    context + "/" + dockerfile,
                    context,
                ],
            )
            (run_dir / f"build-{name}.log").write_text(result.stdout + result.stderr)
            if result.return_code:
                raise RuntimeError(f"image build {name} failed; see build-{name}.log")
        remote(
            "loadgen",
            "sudo",
            "systemd-run",
            "--unit=nanolab-loadgen",
            "--working-directory=/opt/nanolab",
            "--setenv=PYTHONPATH=/opt/nanolab",
            "/opt/nanolab/venv/bin/python",
            "-m",
            "nanolab.calibration.loadgen",
            f"http://{hosts['stack']}:8080",
            stages["loadgen"] + "/token",
            "/opt/nanolab/loadgen-results",
        )
        remote(
            "stack",
            "sudo",
            "systemd-run",
            "--unit=nanolab-calibration",
            "--working-directory=/opt/nanolab",
            "--setenv=PYTHONPATH=/opt/nanolab",
            "--property=StandardOutput=append:/opt/nanolab/driver.log",
            "--property=StandardError=append:/opt/nanolab/driver.log",
            "/opt/nanolab/venv/bin/python",
            "-m",
            "nanolab.calibration.rust_runner",
            stages["stack"] + "/protocol.json",
            f"http://{hosts['loadgen']}:8090",
            stages["stack"] + "/token",
            "/opt/nanolab/results",
        )
        try:
            previous = ""
            while True:
                state = remote(
                    "stack",
                    "systemctl",
                    "show",
                    "nanolab-calibration",
                    "-p",
                    "ActiveState",
                    "-p",
                    "ExecMainStatus",
                )
                tail = remote(
                    "stack", "sudo", "tail", "-n", "2", "/opt/nanolab/driver.log"
                )
                if tail != previous:
                    print(tail, flush=True)
                    previous = tail
                if (
                    "ActiveState=active" not in state
                    and "ActiveState=activating" not in state
                ):
                    if "ExecMainStatus=0" not in state:
                        raise RuntimeError(
                            "stack calibration failed; raw evidence will be downloaded"
                        )
                    break
                time.sleep(15)
        finally:
            retrieval_errors = []
            for role in ("stack", "loadgen"):
                try:
                    retrieve(role)
                except Exception as error:
                    preserve_roles.add(role)
                    retrieval_errors.append(
                        {"role": role, "vm": requests[role].name, "error": str(error)}
                    )
            if retrieval_errors:
                write_json(
                    run_dir / "retrieval-failure.json",
                    {
                        "resource_group": azure.resource_group,
                        "failures": retrieval_errors,
                    },
                )
                raise RuntimeError("result retrieval incomplete; affected VMs retained")

    workflow.add(
        call("Build and measure the five Rust functions", collect),
        requires=tuple(resources.values()),
    )
    try:
        workflow.run()
    except BaseException as error:
        write_json(
            run_dir / "failure.json",
            {"error": str(error), "type": type(error).__name__},
        )
        raise
    finally:
        token.unlink(missing_ok=True)
        remaining = json.loads(
            command(
                "az",
                "vm",
                "list",
                "-g",
                azure.resource_group,
                "--query",
                "[].name",
                "-o",
                "json",
            )
        )
        write_json(
            run_dir / "cleanup.json",
            {
                "remaining_owned_vms": sorted(
                    set(remaining) & {r.name for r in requests.values()}
                )
            },
        )
