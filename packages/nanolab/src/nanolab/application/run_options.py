"""Checks a scenario's run options pass before anything is provisioned.

They raise `ValueError`: the CLI reports it as a bad parameter, the TUI as a
configuration error.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from nanolab.config import EnvironmentConfig, ScenarioConfig
from nanolab.config.environment import require_offload_environment


@dataclass(frozen=True)
class RunOptions:
    """What an operator can ask of one run or plan, besides its two inputs."""

    keep: bool = False
    resume: bool = False
    teardown: bool = False
    only: str | None = None
    start: str | None = None
    until: str | None = None
    control_plane_url: str | None = None
    prometheus_url: str | None = None
    run_dir: Path | None = None

    @property
    def partial(self) -> bool:
        """Whether only some of the tasks were selected."""
        return any(value is not None for value in (self.only, self.start, self.until))

    @property
    def external_urls(self) -> bool:
        """Whether an endpoint the run does not own was given."""
        return self.control_plane_url is not None or self.prometheus_url is not None


def refuse_foreign_server(
    scenario: ScenarioConfig, control_plane_url: str | None
) -> None:
    """Refuse an endpoint for a cli scenario, which judges the server it starts.

    Nothing identifies the version, language or modules of a server started elsewhere.
    """
    if scenario.workflow == "cli" and control_plane_url is not None:
        raise ValueError(
            "a cli scenario starts its own server; --control-plane-url does not apply"
        )


def validate_contract_options(
    scenario: ScenarioConfig, environment: EnvironmentConfig, options: RunOptions
) -> None:
    """Refuse the options a contract run, which owns its whole lifecycle, ignores."""
    if scenario.workflow != "contract":
        return
    if environment.provider != "local":
        raise ValueError("contract requires a local environment")
    if (
        options.keep
        or options.resume
        or options.teardown
        or options.partial
        or options.external_urls
    ):
        raise ValueError(
            "contract requires its complete owned lifecycle; keep, resume, teardown, "
            "partial selection and external endpoints are unsupported"
        )


def validate_heap_options(environment: EnvironmentConfig, options: RunOptions) -> None:
    """Refuse what a heap analysis, which owns its lifetime, cannot do."""
    if options.resume or options.partial:
        raise ValueError(
            "heap analysis requires its complete uninterrupted "
            "lifecycle; partial selection or resume is unsupported"
        )
    if environment.provider != "local":
        raise ValueError(
            "heap analysis currently requires a local container environment"
        )
    if options.external_urls:
        raise ValueError(
            "heap analysis owns its endpoints; external URL overrides are unsupported"
        )
    if options.teardown:
        raise ValueError("heap analysis does not support --teardown")
    if options.keep:
        raise ValueError(
            "--keep is not supported for heap analysis; MAT "
            "requires the deployment to be released"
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
    if workflow == "cli":
        # Without a recipe, only a machine of its own gives it a server to judge.
        return PROVIDERS[1:]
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
