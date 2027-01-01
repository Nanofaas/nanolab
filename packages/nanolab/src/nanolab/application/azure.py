"""Azure VM locks, pinned base images and endpoint access for experiments."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

from nanolab.application.vm_provider import vm_request_for_role
from nanolab.config import EnvironmentConfig
from nanolab.config.environment import ExecutionRole
from nanolab.core.deployment import CONTROL_PLANE_NODE_PORT, PROMETHEUS_NODE_PORT
from nanolab.core.locks import lock_path, try_lock, unlock
from nanolab.tasks.vm.models import VmRequest

_URN_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")


class VmInUseError(RuntimeError):
    """Another coordinator already holds the lock for these Azure VMs."""


@contextmanager
def azure_vm_lock(
    environment: EnvironmentConfig, *roles: ExecutionRole
) -> Iterator[None]:
    """Lock each distinct Azure VM on this host, even across role aliases."""
    azure = environment.azure
    if not azure or not roles:
        raise ValueError("A VM lock needs an Azure group and at least one role")
    names = set()
    for role in roles:
        name = vm_request_for_role(environment, role).name
        if not name:
            raise ValueError(f"Missing VM name for {role}")
        names.add(name.casefold())
    with ExitStack() as held:
        for name in sorted(names):
            identity = json.dumps([azure.resource_group.casefold(), name])
            digest = hashlib.sha256(identity.encode()).hexdigest()
            descriptor = try_lock(lock_path("nanolab-azure-vm-locks", digest))
            if descriptor is None:
                raise VmInUseError(f"VM operation is already in progress for {name}")
            held.callback(unlock, descriptor)
        yield


def validate_image_urn(urn: str | None) -> None:
    """Require a fully versioned Azure VM image."""
    parts = urn.split(":") if urn is not None else ()
    if (
        len(parts) != 4
        or any(_URN_COMPONENT.fullmatch(part) is None for part in parts)
        or parts[-1].lower() == "latest"
    ):
        raise ValueError("Azure image URN must be an exact, non-latest four-part URN")


AUTO_OPERATOR_SOURCE = "auto"


def resolve_operator_source(provider: object, stack_request: VmRequest) -> str:
    """Return the address the VM sees this operator arriving from, as a /32.

    Asked of the VM rather than of an address-echo service, for two reasons: no
    third party is involved, and this is by definition the address Azure applies
    its rules to — an echo service can only report what it believes. sshd sets
    SSH_CLIENT for the session, and SSH itself stays reachable regardless, so
    this works precisely when it is needed.
    """
    result = provider.exec_argv(  # type: ignore[attr-defined]
        stack_request, ["sh", "-c", 'printf %s "${SSH_CLIENT%% *}"']
    )
    address = (result.stdout or "").strip()
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError as error:
        raise ValueError(
            "could not resolve the operator address from the VM "
            f"(SSH_CLIENT gave {address!r}); set operator_source_cidr explicitly"
        ) from error
    return f"{parsed}/{parsed.max_prefixlen}"


def secure_stack_endpoints(
    environment: EnvironmentConfig,
    provider: object,
    stack_request: VmRequest,
    loadgen_request: VmRequest | None,
    *,
    additional_requests: tuple[VmRequest, ...] = (),
) -> tuple[str, str]:
    """Restrict the stack VM's service ports and return the endpoint URLs.

    Inbound traffic to the control-plane, actuator and Prometheus node ports
    is limited to this operator, the loadgen VM, and explicitly supplied peers.
    Returns the control-plane and Prometheus URLs, reached over the SSH tunnel.
    """
    azure = environment.azure
    # `azure` is narrowed, not guarded: EnvironmentConfig validates it. The
    # source CIDR is not, and a None one would restrict the ports to nothing
    # while reading as if it had restricted them, so it is a real precondition.
    if azure is None or azure.operator_source_cidr is None:
        raise ValueError(
            "secure_stack_endpoints requires an azure operator source CIDR"
        )
    stack_host = provider.connection_host(stack_request)  # type: ignore[attr-defined]
    operator = azure.operator_source_cidr
    if operator == AUTO_OPERATOR_SOURCE:
        operator = resolve_operator_source(provider, stack_request)
    if ipaddress.ip_network(operator, strict=True).prefixlen == 0:
        raise ValueError("Azure operator source CIDR must be a restricted network")
    sources = (operator,)
    peers = (
        *((loadgen_request,) if loadgen_request is not None else ()),
        *additional_requests,
    )
    for peer in peers:
        peer_address = ipaddress.ip_address(
            provider.connection_host(peer)  # type: ignore[attr-defined]
        )
        sources = tuple(
            dict.fromkeys((f"{peer_address}/{peer_address.max_prefixlen}", *sources))
        )
    provider.restrict_inbound_sources(  # type: ignore[attr-defined]
        stack_request,
        ports=(CONTROL_PLANE_NODE_PORT, 30081, PROMETHEUS_NODE_PORT),
        source_cidrs=sources,
    )
    return (
        f"http://{stack_host}:{CONTROL_PLANE_NODE_PORT}",  # NOSONAR (S5332): SSH tunnel
        f"http://{stack_host}:{PROMETHEUS_NODE_PORT}",  # NOSONAR (S5332): SSH tunnel
    )
