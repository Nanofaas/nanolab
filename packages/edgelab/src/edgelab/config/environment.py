"""Machines of an experiment: NanoLab's environment, plus sites and placement."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import Any, Literal

from nanolab.api import EnvironmentConfig
from pydantic import BaseModel, ConfigDict, Field, model_validator


class MultipassSite(BaseModel):
    """A remote Multipass host that one-shot nodes can be placed on.

    `ssh` is the destination the operator runs commands through; `address` is
    the host's LAN address, on which its VMs' services are published;
    `multipass` is the client binary on that host.

    A host behind a NAT that forwards only SSH sets `tunnel`: `address` is then
    an address of the operator, where operator-owned `ssh -L` tunnels publish
    the VMs' services, and everyone (operator, peers, the site's own VMs)
    reaches them there.
    """

    model_config = ConfigDict(extra="forbid")

    ssh: str = Field(min_length=1)
    address: str
    # The VMs' architecture selects which prebuilt images they receive.
    architecture: Literal["arm64", "amd64"]
    multipass: str = "multipass"
    # Injected into the site's VMs; the operator reaches them through the site.
    vm_ssh_key: str = Field(default="~/.ssh/id_ed25519_nanolab_vm", alias="vmSshKey")
    tunnel: bool = False

    @model_validator(mode="after")
    def validate_address(self) -> MultipassSite:
        """Require a literal address: published endpoints are built from it."""
        try:
            IPv4Address(self.address)
        except ValueError as error:
            raise ValueError("site address must be an IPv4 address") from error
        return self


class OperatorLogging(BaseModel):
    """The single Loki a multi-site run owns on the operator.

    Loki is the workbench's container, published on the operator's loopback
    only; each site's VMs and the cloud reach it through a reverse SSH tunnel.
    `cpus` keeps it off the generator's CPUs.
    """

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def refuse_removed_fields(cls, data: Any) -> Any:
        """Name the pinned-binary fields the workbench Loki container replaced."""
        if isinstance(data, dict):
            for field in ("lokiBinary", "lokiSha256"):
                if field in data:
                    raise ValueError(
                        f"logging.{field} was removed: the workbench runs Loki "
                        "as a container; delete it from the environment file"
                    )
        return data

    port: int = Field(default=43100, ge=1024, le=65534)
    cpus: list[int] = Field(min_length=1)


AZURE_SITE = "azure"


class OpenTofuConfig(BaseModel):
    """Executable, provider mirror and VM storage for one-shot fleet provisioning."""

    model_config = ConfigDict(extra="forbid")
    binary: str = Field(default="tofu", min_length=1)
    cli_config_file: str | None = Field(default=None, alias="cliConfigFile")
    storage_path: str | None = Field(default=None, alias="storagePath")


class OneShotEnvironment(EnvironmentConfig):
    """An environment file whose nodes may be placed on other machines.

    `sites` and `placement` put individual nodes on remote Multipass hosts or
    on Azure instead of the local Multipass daemon. Without them every node
    stays local.
    """

    provisioning: Literal["direct", "opentofu"] = "direct"
    opentofu: OpenTofuConfig = Field(default_factory=OpenTofuConfig)
    sites: dict[str, MultipassSite] = Field(default_factory=dict)
    placement: dict[str, str] = Field(default_factory=dict)
    operator_logging: OperatorLogging | None = Field(default=None, alias="logging")

    @model_validator(mode="after")
    def validate_placement(self) -> OneShotEnvironment:
        """Reject a fleet, a placement or logging that the provider cannot hold."""
        if self.provisioning == "opentofu" and self.provider != "multipass":
            raise ValueError("OpenTofu fleet provisioning currently requires Multipass")
        if self.sites or self.placement:
            if self.provider != "multipass":
                raise ValueError("sites and placement require the multipass provider")
            if AZURE_SITE in self.sites:
                raise ValueError(f"site name {AZURE_SITE!r} is reserved")
            if not self.sites:
                raise ValueError("placement requires at least one of the sites")
            unknown = set(self.placement.values()) - {*self.sites, AZURE_SITE}
            if unknown:
                raise ValueError(f"placement names unknown site(s): {sorted(unknown)}")
            if AZURE_SITE in self.placement.values() and self.azure is None:
                raise ValueError("azure configuration is required for azure placement")
        elif self.operator_logging is not None:
            raise ValueError("logging is only meaningful with sites and placement")
        return self

    @property
    def multisite(self) -> bool:
        """Whether nodes are placed on remote sites rather than kept local."""
        return bool(self.placement)

    def site_of(self, node_id: str) -> str | None:
        """Return the site a node is placed on, or None for the local daemon."""
        return self.placement.get(node_id)
