"""One provider check per scenario, shared by catalogue, plan, run and TUI."""

import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nanolab.app.main import app
from nanolab.application.run_options import supported_providers
from nanolab.cli.catalogue import workflow_catalog

ALL = ("local", "multipass", "external", "azure", "proxmox")
REMOTE = ALL[1:]


@pytest.mark.parametrize(
    ("workflow", "backend", "recipe", "expected"),
    [
        ("one-shot-experiment", "container", False, ("multipass",)),
        ("release", None, False, ("azure",)),
        ("module-cost", "k8s", False, ("azure",)),
        ("idle-reactivation", "k8s", False, REMOTE),
        ("contract", "container", False, ("local",)),
        ("heap-analysis", "container", False, ("local",)),
        ("loadtest", "container", False, ("local",)),
        ("soak", "container", False, ("local",)),
        ("cli", "container", False, ("local",)),
        ("cli", "k8s", False, REMOTE),
        ("validate", "container", False, ALL),
        ("loadtest", "containerd", False, ("local", "multipass")),
        ("soak", "containerd", False, ("local", "multipass")),
        ("validate", "containerd", False, ("local", "multipass")),
        ("loadtest", "k8s", False, ALL),
        ("offload", None, False, ALL),
        ("validate", "container", True, ("local",)),
        ("soak", "container", True, ("local",)),
        ("validate", "containerd", True, ("multipass",)),
        ("validate", "k8s", True, ("local", "multipass")),
        ("cli", "k8s", True, ("local",)),
    ],
)
def test_each_scenario_shape_names_the_providers_its_builders_accept(
    workflow, backend, recipe, expected
):
    assert supported_providers(workflow, backend, recipe=recipe) == expected


def _write(tmp_path: Path, scenario: dict[str, object], provider: str):
    scenario_path, environment = tmp_path / "s.yaml", tmp_path / "env.yaml"
    scenario_path.write_text(yaml.safe_dump(scenario))
    environment.write_text(
        yaml.safe_dump({"provider": provider, "roles": {"stack": {"host": "edge"}}})
    )
    return scenario_path, environment


@pytest.mark.parametrize("command", ["run", "plan"])
def test_an_unsupported_provider_is_a_usage_error_naming_the_supported_ones(
    tmp_path, command
):
    """It escaped from a builder as a traceback, after provisioning for run."""
    scenario, environment = _write(
        tmp_path,
        {
            "workflow": "loadtest",
            "backend": "container",
            "functions": ["word-stats-java"],
        },
        "external",
    )

    result = CliRunner().invoke(
        app, [command, str(scenario), "--environment", str(environment)]
    )

    assert result.exit_code == 2, result.output
    assert "container loadtest runs on local" in result.output
    assert "not external" in result.output


@pytest.mark.nanofaas
def test_plan_reports_a_missing_operator_input_as_a_usage_error(tmp_path):
    """A builder's ValueError named the input; plan printed it as a traceback."""
    scenario, environment = _write(
        tmp_path,
        {
            "workflow": "loadtest",
            "backend": "containerd",
            "functions": ["word-stats-java"],
        },
        "local",
    )

    result = CliRunner().invoke(
        app, ["plan", str(scenario), "--environment", str(environment)]
    )

    assert result.exit_code == 2, result.output
    assert "containerdMavenRepository is required" in result.output


def test_the_catalogue_lists_providers_per_scenario_not_per_workflow(tmp_path):
    """A union per workflow advertised container loadtests on every provider."""
    (tmp_path / "local-only.yaml").write_text(
        "workflow: loadtest\nbackend: container\n"
    )
    (tmp_path / "anywhere.yaml").write_text("workflow: loadtest\nbackend: k8s\n")
    (tmp_path / "pilot.yaml").write_text(
        "workflow: loadtest\nbackend: k8s\nexperiment01: {}\n"
    )

    catalog = workflow_catalog(tmp_path)

    assert catalog["loadtest"] == (
        ("anywhere.yaml", ALL),
        ("local-only.yaml", ("local",)),
    )
    # Its only entry point is `compare`; the catalogue says so.
    assert catalog["compare"] == (("pilot.yaml", ALL),)


# Why a supported pair may still not compile from the bundled presets: an input
# the operator supplies, never the provider. A new reason fails the test below
# until it is classified here.
_INPUT_REASONS = (
    "containerdMavenRepository is required",
    "Supply historical release recipes in a recipes directory beside the scenario",
    "input artifact not found",
    "requires remote stack and dedicated loadgen roles",
    "comparison scenario; run it with `nanolab compare",
    "HPAScaleToZero",
    "offload needs distinct edge and cloud machines",
    "whole-VM telemetry overhead qualification is required",
    "does not match the committed nanoFaaS project version",
    "module-cost requires workflow-created Azure Spot machines",
    "contract requires a Linux amd64/arm64 host",
    "placement must name every node",
    "No such file or directory",
    # A failed command, raw or as a usage error, means the builder accepted the
    # provider and then read the checkout: under pytest NANOFAAS_ROOT is the
    # conftest's `git archive` export, with no git metadata.
    "returned non-zero exit status",
)
_ONE_PER_PROVIDER = (
    "local.yaml",
    "multipass.yaml",
    "external.yaml.example",
    "azure.yaml.example",
    "proxmox.yaml.example",
)


@pytest.mark.nanofaas
def test_no_builder_refuses_a_provider_the_shared_rule_accepts(tmp_path, monkeypatch):
    from nanolab.application.inputs import load_environment
    from nanolab.workspace.paths import bundled_assets_root

    monkeypatch.setenv("NANOLAB_WORKSPACE", str(tmp_path))
    presets = bundled_assets_root() / "presets"
    shapes: dict[tuple[str, str | None, bool], Path] = {}
    for path in sorted((presets / "scenarios").glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("workflow"), str):
            key = (data["workflow"], data.get("backend"), "recipeProfile" in data)
            shapes.setdefault(key, path)
    refused = []
    for (workflow, backend, recipe), scenario in shapes.items():
        # The archived release scenario only supports retained-run teardown.
        # test_archived_release_guides_users_before_provisioning covers plan/run.
        if workflow == "release":
            continue
        for name in _ONE_PER_PROVIDER:
            environment = presets / "environments" / name
            if load_environment(environment).provider not in supported_providers(
                workflow, backend, recipe=recipe
            ):
                continue
            result = CliRunner().invoke(
                app, ["plan", str(scenario), "--environment", str(environment)]
            )
            # Rich wraps the message inside a box; read it without the frame.
            text = " ".join(
                re.sub("[│╭╮╰╯─]", " ", f"{result.output} {result.exception}").split()
            )
            if result.exit_code and not any(r in text for r in _INPUT_REASONS):
                refused.append((scenario.name, name, result.exit_code, text[-200:]))
    assert refused == []
