#!/usr/bin/env python3
"""Capture baseline plan topology for every inventoried preset/provider shape.

No workflow is run. Examples supply planning inputs only, never authorization
to provision the provider. Plan errors remain in the output denominator.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from nanolab.application.inputs import load_environment, load_scenario
from nanolab.application.run_options import supported_providers
from nanolab.plans.dispatch import build_scenario_workflow
from nanolab.workspace.paths import ToolPaths, discover_tool_root

ENVIRONMENTS = {
    "local": "local.yaml",
    "multipass": "multipass.yaml",
    "external": "external.yaml.example",
    "azure": "azure.yaml.example",
    "proxmox": "proxmox.yaml.example",
}


def capture(scenario_path: Path, provider: str, output: Path) -> dict:
    """Record dependencies, resource kinds and task identities or a diagnostic."""
    scenario = load_scenario(scenario_path)
    assets = discover_tool_root()
    recipe = scenario.recipe_profile is not None
    source = Path(
        os.environ["NANOFAAS_PLATFORM_ROOT" if recipe else "NANOFAAS_JAVA_ROOT"]
    )
    environment_file = ENVIRONMENTS[provider]
    if provider == "multipass" and scenario.workflow.startswith("one-shot-"):
        environment_file = "multipass-one-shot.yaml.example"
    if provider == "multipass" and scenario.workflow.startswith("offload"):
        environment_file = "multipass-offload.yaml"
    row = {
        "scenario": scenario_path.name,
        "workflow": scenario.workflow,
        "provider": provider,
        "backend": scenario.backend or "k8s",
        "recipe": str(scenario.recipe_profile) if recipe else None,
        "source_root": str(source),
        "environment": environment_file,
        "e2e": {
            phase: {impl: "BLOCKED" for impl in ("java", "rust")}
            for phase in ("baseline", "candidate")
        },
        "e2e_reason": "Not executed; plan compilation is not E2E evidence",
    }
    started = time.monotonic()
    try:
        environment = load_environment(assets / "environments" / environment_file)
        workflow = build_scenario_workflow(
            scenario,
            environment,
            paths=ToolPaths.from_roots(source, assets, workspace_root=output),
            control_plane_url="http://127.0.0.1:18080",
            run_dir=output / scenario_path.stem / provider,
            dry_run=True,
            scenario_path=scenario_path,
        )
        compiled = workflow.compile()
        acquired = {
            id(t.resource): t.task_id for t in compiled.tasks if t.kind == "acquire"
        }
        row["tasks"] = [
            {
                "id": t.task_id,
                "title": t.task.title,
                "kind": t.kind,
                "type": f"{type(t.task).__module__}.{type(t.task).__qualname__}",
                "requires": [acquired[id(r)] for r in t.required_resources],
                "resource": acquired.get(id(t.resource)) if t.resource else None,
            }
            for t in compiled.tasks
        ]
        row["plan_status"] = "PASS"
    except Exception as error:  # noqa: BLE001 - record each failed plan, retain the row
        row["plan_status"] = "BLOCKED"
        row["diagnostic"] = f"{type(error).__name__}: {error}"
    row["elapsed_seconds"] = time.monotonic() - started
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    assets = discover_tool_root()
    for path in sorted((assets / "scenarios").glob("*.yaml")):
        try:
            config = load_scenario(path)
        except ValueError:
            # Policy-only files are not workflows; the inventory records inputs.
            continue
        for provider in supported_providers(
            config.workflow, config.backend, recipe=config.recipe_profile is not None
        ):
            print(
                json.dumps(capture(path, provider, args.output), sort_keys=True),
                flush=True,
            )
