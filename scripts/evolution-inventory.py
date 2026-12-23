#!/usr/bin/env python3
"""Capture reachable NanoLab entry points and preset inputs without execution.

This discovery is a guard against unreviewed additions, not proof of E2E coverage.
Provider/access rows and compiled plans need separate evidence.
"""

from __future__ import annotations

import json
from typing import get_args

import yaml
from nanolab.app.main import app
from nanolab.application.run_options import supported_providers
from nanolab.config.environment import EnvironmentConfig, ProviderName
from nanolab.config.scenario import BackendName, ScenarioConfig, WorkflowName
from nanolab.workspace.paths import discover_tool_root
from typer.main import get_command


def command_inventory(command, prefix="") -> dict:
    """Include nested commands and their options, defaults and required inputs."""
    result = {}
    for name, child in sorted(getattr(command, "commands", {}).items()):
        path = f"{prefix} {name}".strip()
        result[path] = [
            {
                "name": p.name,
                "options": p.opts,
                "required": p.required,
                "default": str(p.default),
                "type": p.type.name,
                "choices": list(getattr(p.type, "choices", ())),
            }
            for p in child.params
        ]
        result.update(command_inventory(child, path))
    return result


def inventory() -> dict:
    """Read public configuration and actual registered CLI commands."""
    presets = discover_tool_root()
    scenarios = {}
    for path in sorted((presets / "scenarios").glob("*.yaml")):
        data = yaml.safe_load(path.read_text())
        if not isinstance(data, dict) or "workflow" not in data:
            continue
        scenarios[path.name] = {
            "input": data,
            "providers": list(
                supported_providers(
                    data["workflow"],
                    data.get("backend"),
                    recipe="recipeProfile" in data,
                )
            ),
            "entry": "compare" if "experiment01" in data else data["workflow"],
        }
    return {
        "schema_version": 1,
        "commands": command_inventory(get_command(app)),
        "workflow_names": list(get_args(WorkflowName)),
        "backend_names": list(get_args(BackendName)),
        "provider_names": list(get_args(ProviderName)),
        "scenario_fields": sorted(ScenarioConfig.model_fields),
        "scenario_schema": ScenarioConfig.model_json_schema(),
        "environment_schema": EnvironmentConfig.model_json_schema(),
        "scenarios": scenarios,
        "recipes": {
            p.name: yaml.safe_load(p.read_text())
            for p in sorted((presets / "recipes").glob("*.yaml"))
        },
        "environments": {
            p.name: yaml.safe_load(p.read_text())
            for p in sorted((presets / "environments").glob("*.yaml*"))
        },
    }


if __name__ == "__main__":
    print(json.dumps(inventory(), indent=2, sort_keys=True, default=str))
