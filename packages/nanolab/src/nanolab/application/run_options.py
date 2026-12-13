"""Checks a scenario's run options pass before anything is provisioned.

They raise `ValueError`: the CLI reports it as a bad parameter, the TUI as a
configuration error.
"""

from __future__ import annotations

from pathlib import Path

from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.config.environment import require_offload_environment


def require_cli_endpoint(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    control_plane_url: str | None,
) -> None:
    """Require an endpoint for a k8s cli scenario that provisions nothing."""
    if (
        scenario.workflow == "cli"
        and scenario.backend == "k8s"
        and scenario.recipe_profile is None
        and environment.provider == "local"
        and control_plane_url is None
    ):
        raise ValueError("--control-plane-url is required for a k8s cli scenario")


def validate_contract_options(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    keep: bool = False,
    resume: bool = False,
    teardown: bool = False,
    only: str | None = None,
    start: str | None = None,
    until: str | None = None,
    control_plane_url: str | None = None,
    prometheus_url: str | None = None,
    release_config: Path | None = None,
) -> None:
    """Refuse the options a contract run, which owns its whole lifecycle, ignores."""
    if scenario.workflow != "contract":
        return
    if environment.provider != "local":
        raise ValueError("contract requires a local environment")
    if (
        keep
        or resume
        or teardown
        or any(
            value is not None
            for value in (
                only,
                start,
                until,
                control_plane_url,
                prometheus_url,
                release_config,
            )
        )
    ):
        raise ValueError(
            "contract requires its complete owned lifecycle; keep, resume, teardown, "
            "partial selection, external endpoints and release settings are unsupported"
        )


PROVIDERS = ("local", "multipass", "external", "azure", "proxmox")


def supported_providers(
    workflow: str, backend: str | None, *, recipe: bool
) -> tuple[str, ...]:
    """Name the environment providers a scenario of this shape can run on.

    The one provider rule the catalogue, `plan`, `run` and the TUI share, read
    from the builders' own guards. Those guards stay, with the inputs a
    provider still needs (roles, a Maven repository, a feature gate); a shape
    this table accepts is never refused by them for its provider alone.
    """
    if workflow.startswith("one-shot-"):
        return ("multipass",)
    if workflow in ("release", "module-cost"):
        return ("azure",)
    if workflow == "idle-reactivation":
        return PROVIDERS[1:]
    if workflow in ("contract", "heap-analysis"):
        return ("local",)
    if recipe:
        if backend == "containerd":
            return ("multipass",)
        if backend == "k8s" and workflow != "cli":
            return ("local", "multipass")
        return ("local",)
    if backend == "containerd":
        # Its build needs a Maven repository, local or staged into Multipass.
        return ("local", "multipass")
    if backend == "container" and workflow != "validate":
        return ("local",)
    return PROVIDERS


def validate_scenario_environment(
    scenario: ScenarioConfig,
    environment: EnvironmentConfig,
    *,
    keep: bool = False,
) -> None:
    """Refuse an environment the scenario cannot run on, before provisioning.

    Offload needs distinct edge and cloud machines; a cli container scenario
    needs a local environment and cannot be kept.
    """
    providers = supported_providers(
        scenario.workflow, scenario.backend, recipe=scenario.recipe_profile is not None
    )
    if environment.provider not in providers:
        shape = " ".join(
            part
            for part in (
                "recipe" if scenario.recipe_profile is not None else "",
                scenario.backend or "",
                scenario.workflow,
            )
            if part
        )
        raise ValueError(
            f"{shape} runs on {', '.join(providers)}, not {environment.provider}"
        )
    if scenario.workflow == "offload-loadtest":
        require_offload_environment(environment)
    if scenario.workflow != "cli" or scenario.backend != "container":
        return
    if environment.provider != "local":
        raise ValueError("cli container scenario requires a local environment")
    if keep:
        raise ValueError("--keep is not supported for a cli container scenario")
