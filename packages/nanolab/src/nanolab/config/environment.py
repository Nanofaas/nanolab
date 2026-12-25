"""Where a run executes: the provider, its machines and their settings.

`EnvironmentConfig` is the parsed environment file. Besides the provider it
carries one `RoleTarget` per execution role and whichever provider block the
selected provider needs, and it validates that the two agree.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from nanolab.core.execution import ExecutionRole

ProviderName = Literal["local", "multipass", "external", "azure", "proxmox"]


class RoleTarget(BaseModel):
    """One machine a role runs on, and how to reach it.

    Every field has a default, so a role only states what differs from the
    local case; the provider validator decides which fields an environment is
    actually required to set.
    """

    model_config = ConfigDict(extra="forbid")

    provider: Literal["azure"] | None = None
    name: str | None = None
    host: str | None = None
    user: str = "ubuntu"
    home: str | None = None
    kubeconfig: str | None = None
    cpus: int = Field(default=4, gt=0)
    memory: str = "12G"
    disk: str = "30G"
    hpa_scale_to_zero: bool = Field(default=False, alias="hpaScaleToZero")

    @property
    def remote_home(self) -> str:
        """Where this role's user lives on its machine.

        On the model rather than in a helper: two modules had grown their own
        copy of the rule with different signatures, and neither could be found
        from the other.
        """
        return self.home or ("/root" if self.user == "root" else f"/home/{self.user}")


class AzureEnvironment(BaseModel):
    """The Azure resources an azure-provider run provisions its machines from.

    The image URNs and VM sizes are per-role, because the release phases build
    one arm64 image on a native Ampere VM while the run itself happens on the
    amd64 pair.
    """

    model_config = ConfigDict(extra="forbid")

    resource_group: str
    location: str
    image_urn: str | None = None
    ssh_key_path: str | None = None
    operator_source_cidr: str | None = None
    priority: Literal["Regular", "Spot"] = "Regular"
    eviction_policy: Literal["Delete", "Deallocate"] | None = None
    max_bid_price: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    vm_size: str = "Standard_D4s_v5"
    loadgen_vm_size: str = "Standard_B1s"
    loadgen_image_urn: str | None = None
    # Native ARM64 builder (Ampere): used by the release arm64 phases.
    arm_vm_size: str = "Standard_D8ps_v5"
    arm_image_urn: str | None = None
    # Where the OpenTofu workspace (the state a VM is deleted from) lives;
    # the SDK default is ~/.azure-vm-sdk. Used by one-shot Azure placement.
    work_dir: str | None = None
    # Architecture of `vm_size`, for one-shot placement's per-architecture images.
    architecture: Literal["arm64", "amd64"] = "amd64"

    def image_for_role(self, role: ExecutionRole) -> str | None:
        """Select the OS image for this VM, preserving the shared x86 default."""
        if role == "arm-builder":
            return self.arm_image_urn
        if role == "loadgen" and self.loadgen_image_urn is not None:
            return self.loadgen_image_urn
        return self.image_urn


class ProxmoxEnvironment(BaseModel):
    """How to reach one Proxmox node, and which template to clone VMs from."""

    model_config = ConfigDict(extra="forbid")

    host: str
    node: str
    user: str = "root@pam"
    password_env: str = "PROXMOX_PASSWORD"
    template_id: int | None = None
    ssh_key_path: str | None = None


class EnvironmentConfig(BaseModel):
    """A parsed environment file: the provider, its roles and its settings.

    The validator runs at construction, so an instance that exists is one whose
    provider has everything it needs to provision: a named stack for multipass
    and external, and the matching `azure` or `proxmox` block otherwise.
    """

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName
    roles: dict[ExecutionRole, RoleTarget] = Field(default_factory=dict)
    azure: AzureEnvironment | None = None
    proxmox: ProxmoxEnvironment | None = None
    containerd_maven_repository: Path | None = Field(
        default=None, alias="containerdMavenRepository"
    )
    _containerd_maven_token: str = PrivateAttr(default_factory=lambda: uuid4().hex[:12])

    @property
    def containerd_maven_token(self) -> str:
        """The identity of this environment instance's owned Maven stage."""
        return self._containerd_maven_token

    @model_validator(mode="after")
    def validate_provider(self) -> EnvironmentConfig:
        """Reject an environment whose provider is missing what it needs.

        An after-validator, so it returns the instance unchanged once every
        requirement of the selected provider is satisfied.
        """
        for role, target in self.roles.items():
            if target.provider is None:
                continue
            if role != "cloud" or self.provider != "multipass":
                raise ValueError(
                    "only the cloud role on multipass may override provider"
                )
            if self.azure is None or not target.name:
                raise ValueError(
                    "Azure cloud requires azure configuration and a cloud name"
                )
        if self.provider == "multipass":
            stack = self.roles.get("stack")
            if stack is None or not stack.name:
                raise ValueError("stack name is required for multipass provider")
        if self.provider == "external":
            stack = self.roles.get("stack")
            if stack is None or not stack.host:
                raise ValueError("stack host is required for external provider")
            loadgen = self.roles.get("loadgen")
            if loadgen is not None and not loadgen.host:
                raise ValueError("loadgen host is required for external provider")
        if self.provider == "azure" and self.azure is None:
            raise ValueError("azure configuration is required for azure provider")
        if self.provider == "proxmox" and self.proxmox is None:
            raise ValueError("proxmox configuration is required for proxmox provider")
        if (
            self.containerd_maven_repository is not None
            and not self.containerd_maven_repository.is_absolute()
        ):
            raise ValueError("containerdMavenRepository must be an absolute host path")
        return self

    def role_provider(self, role: ExecutionRole) -> ProviderName:
        """Return the role provider, including the Azure cloud override."""
        return self.target(role).provider or self.provider

    def target(self, role: ExecutionRole) -> RoleTarget:
        """Return the machine a role runs on, following the fallback chain.

        An unset role inherits rather than erroring: stack, cloud and
        arm-builder resolve to the host target, and loadgen falls back to the
        stack. With no host entry either, the returned `RoleTarget` carries the
        model defaults.
        """
        if role == "faasd":
            if role not in self.roles:
                raise ValueError("faasd requires a dedicated role target")
            return self.roles[role]
        if role == "host":
            return self.roles.get("host", RoleTarget())
        if role == "stack":
            return self.roles.get("stack", self.target("host"))
        if role == "cloud":
            return self.roles.get("cloud", self.target("stack"))
        if role == "arm-builder":
            return self.roles.get("arm-builder", self.target("stack"))
        return self.roles.get("loadgen", self.target("stack"))


def require_offload_environment(environment: EnvironmentConfig) -> None:
    """Refuse a remote edge/cloud pair that is implicit or one machine.

    A local environment co-locates both on purpose. Remote ones fell back to
    the host target and failed late on an unbound cloud executor.
    """
    if environment.provider == "local":
        return
    identities = [
        (environment.roles[role].name or environment.roles[role].host or "").casefold()
        if role in environment.roles
        else ""
        for role in ("stack", "cloud")
    ]
    if not all(identities) or identities[0] == identities[1]:
        raise ValueError(
            "offload needs distinct edge and cloud machines: declare roles "
            "stack and cloud, each with its own name or host"
        )


def require_experiment_environment(environment: EnvironmentConfig) -> None:
    """Reject ambiguous B4 ownership and network placement before provisioning."""
    roles: tuple[ExecutionRole, ...] = ("stack", "cloud", "loadgen")
    if environment.provider == "local" or any(
        role not in environment.roles for role in roles
    ):
        raise ValueError("B4 needs three distinct remote roles: stack, cloud, loadgen")
    if any(
        not (environment.roles[role].name or environment.roles[role].host)
        for role in roles
    ):
        raise ValueError("B4 needs an explicit machine identity for every role")
    for field in ("name", "host"):
        values = [getattr(environment.roles[role], field) for role in roles]
        supplied = [value.casefold() for value in values if value]
        if len(supplied) != len(set(supplied)):
            raise ValueError("B4 needs distinct edge, cloud and generator machines")
    if environment.role_provider("cloud") == "azure":
        if environment.azure is None or environment.azure.priority != "Spot":
            raise ValueError("B4 cloud must use workflow-created Azure Spot")
        if environment.roles["cloud"].host:
            raise ValueError("B4 cloud must be created by the workflow, not precreated")
        source = environment.azure.operator_source_cidr
        if (
            source not in (None, "auto")
            and ipaddress.ip_network(source, strict=True).prefixlen == 0
        ):
            raise ValueError("Azure operator source CIDR must be a restricted network")
