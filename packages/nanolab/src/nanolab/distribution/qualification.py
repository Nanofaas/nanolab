"""Qualify the exact verified images locally or on one disposable Spot worker."""

import json
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from nanolab.application.azure import (
    azure_vm_lock,
    validate_image_urn,
)
from nanolab.application.vm_provider import vm_request_for_role
from nanolab.assets.diagnostics.distribution_qr import qualify
from nanolab.assets.diagnostics.qr_probe import (
    MEASURED_PNG_SHA256,
    QR_PAYLOAD_FILE,
    QR_PAYLOAD_SHA256,
    read_qr_payload,
)
from nanolab.config.environment import EnvironmentConfig, ExecutionRole
from nanolab.tasks.components.bootstrap import plan_vm_provision_base
from nanolab.tasks.provisioning import (
    ProvisionedRole,
    provider_for,
    provision_roles,
    scenario_context,
)
from nanolab.tasks.provisioning.resources import vm_exists
from nanolab.tasks.recipes.workflow import (
    RecipeDistribution,
    RecipeImage,
    require_object,
    require_string,
)
from nanolab.tasks.vm.models import vm_remote_home
from nanolab.tasks.vm.transfer import remote_command, transfer_to
from nanolab.workspace.paths import bundled_assets_root


def qr_sdk(profile: dict) -> str:
    """Resolve the single QR SDK before starting a potentially expensive build."""
    control = require_object(profile.get("controlPlane"), "controlPlane")
    functions = profile.get("functions", [])
    if not isinstance(functions, list):
        raise ValueError("Expected a list of profile functions")
    matches = [
        f for f in functions if require_object(f, "function").get("name") == "qr-code"
    ]
    if not control.get("container") or len(matches) != 1:
        raise ValueError("--qualify requires a control-plane image and one QR function")
    return require_string(matches[0].get("sdk"), "QR SDK")


def validate_worker(environment: EnvironmentConfig, arch: str) -> ExecutionRole:
    """Reject unsupported targets before building images or allocating resources."""
    role: ExecutionRole = "arm-builder" if arch == "arm64" else "stack"
    if environment.provider == "local":
        return role
    azure = environment.azure
    if environment.provider != "azure" or not azure or azure.priority != "Spot":
        raise ValueError("QR qualification requires local or Azure Spot")
    target = environment.target(role)
    if role not in environment.roles or not target.name or target.host:
        raise ValueError(
            f"Configure a named, managed Spot {role} with a pinned OS image"
        )
    validate_image_urn(azure.image_for_role(role))
    return role


def _spot_probe(
    environment: EnvironmentConfig,
    arch: str,
    server: str,
    function: str,
    payload: bytes,
    expected: str,
    requests: int,
) -> dict:
    role = validate_worker(environment, arch)
    request = vm_request_for_role(environment, role)
    assets = bundled_assets_root()
    provider = provider_for(request, assets)
    operations = plan_vm_provision_base(
        scenario_context(assets, request, assets),
        discover_private_key=False,
        runtime_only=True,
    )
    entry = ProvisionedRole(role, request, operations)
    home = PurePosixPath(vm_remote_home(request))
    scripts = assets / "diagnostics"
    with azure_vm_lock(environment, role), TemporaryDirectory() as tmp:
        if vm_exists(provider, request):
            raise ValueError(f"Refusing an existing worker: {request.name}")
        payload_file = Path(tmp) / QR_PAYLOAD_FILE
        payload_file.write_bytes(payload)
        archive = Path(tmp) / "images.tar"
        subprocess.run(
            ["docker", "image", "save", "-o", str(archive), server, function],
            check=True,
            timeout=600,
        )
        with provision_roles(provider, (entry,), repo_root=assets, assets_root=assets):
            for file in (
                archive,
                scripts / "qr_probe.py",
                scripts / "distribution_qr.py",
                payload_file,
            ):
                transfer_to(provider, request, file, home / file.name)
            remote_command(
                provider, request, ("docker", "load", "-i", str(home / archive.name))
            )
            raw = remote_command(
                provider,
                request,
                (
                    "python3",
                    "-I",
                    str(home / "distribution_qr.py"),
                    arch,
                    server,
                    function,
                    str(home / payload_file.name),
                    expected or "-",
                    str(requests),
                ),
            )
            return json.loads(raw)


def qualify_images(
    distribution: RecipeDistribution[RecipeImage | None],
    sdk: str,
    arch: str,
    environment: EnvironmentConfig,
    requests: int,
) -> dict:
    """Run the same probe by immutable image IDs locally and on Spot."""
    server = distribution.control_plane().image
    function = distribution.function("qr-code", sdk).image
    if server is None or function is None:
        raise ValueError("Missing verified QR images")
    control_id, qr_id = server.id, function.id
    payload = read_qr_payload(
        bundled_assets_root() / "presets/scenarios/payloads" / QR_PAYLOAD_FILE,
        QR_PAYLOAD_SHA256,
    )
    expected = MEASURED_PNG_SHA256 if sdk == "rust" else None
    if environment.provider == "local":
        probe = qualify(arch, control_id, qr_id, payload, expected, requests)
    else:
        probe = _spot_probe(
            environment, arch, control_id, qr_id, payload, expected or "", requests
        )
    require_object(probe, "qualification report")
    benchmark = require_object(probe.get("benchmark", {}), "benchmark")
    if (
        probe.get("smoke") != "passed"
        or probe.get("architecture") != arch
        or probe.get("controlPlaneId") != control_id
        or probe.get("functionId") != qr_id
        or (expected and probe.get("pngSha256") != expected)
        or benchmark.get("requests", 0) != requests
    ):
        raise ValueError("Worker result differs from the qualification request")
    return {
        **probe,
        "provider": environment.provider,
        "payloadSha256": QR_PAYLOAD_SHA256,
    }
