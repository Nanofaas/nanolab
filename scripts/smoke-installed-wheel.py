"""Smoke-test installed catalogue, presets and writable outputs without a checkout."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> None:
    """Run entirely within a disposable operator workspace."""
    installed_root = (
        Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(sys.prefix).resolve()
    )
    with TemporaryDirectory(prefix="nanolab-wheel-smoke-") as temporary:
        workspace = Path(temporary)
        source = workspace / "nanofaas"
        source.mkdir()
        (source / "build.gradle").write_text("version = '0.18.0'\n")
        (source / "settings.gradle").write_text("rootProject.name = 'nanofaas'\n")
        catalog = workspace / "functions"
        entries = {}
        for runtime, family, name in (
            ("go", "echo", "echo"),
            ("java", "word-stats", "word-stats-java"),
        ):
            entries[family] = {"path": f"functions/{family}"}
            function = catalog / "functions" / family / runtime
            function.mkdir(parents=True)
            (function.parent / "function.yaml").write_text(f"name: {family}\n")
            (function / "Dockerfile").touch()
            (function / "deploy.yaml").write_text(
                json.dumps(
                    {
                        "name": name,
                        "catalog": {"family": family, "runtime": runtime},
                        "x-cli": {
                            "build": {"context": ".", "dockerfile": "Dockerfile"}
                        },
                    }
                )
            )
        (catalog / "catalog.yaml").write_text(
            json.dumps({"schemaVersion": 1, "entries": entries})
        )
        os.environ["NANOFAAS_FUNCTIONS_ROOT"] = str(catalog)
        os.environ["NANOFAAS_ROOT"] = str(source)
        os.environ.pop("NANOLAB_WORKSPACE", None)
        operator = workspace / "operator"
        operator.mkdir()
        os.chdir(operator)

        import nanolab
        from nanolab.app.main import app
        from nanolab.application.inputs import load_environment, load_scenario
        from nanolab.calibration.runner import stage_probe
        from nanolab.functions.catalog import list_functions
        from nanolab.tasks.soak.helper_build import (
            BASES_LOCK,
            BUILD_CONTEXT,
            DOCKERFILE,
            MAT_LOCK,
        )
        from nanolab.tui.app import NanofaasTUI
        from nanolab.workspace.paths import default_tool_paths
        from typer.testing import CliRunner

        assert {item.key for item in list_functions()} == {
            "echo-go",
            "word-stats-java",
            "tool-metrics-echo",
        }
        assert Path(nanolab.__file__).is_relative_to(installed_root)
        stage_probe(workspace / "probe-build")
        from importlib.resources import files

        assets = files("nanolab").joinpath("assets")
        from nanolab.comparison.profiles import (
            comparison_profiles,
            experiment_01_profiles,
        )
        from nanolab.images.control_plane_variants import RUNTIME_GC_KEYS

        presets = Path(str(assets.joinpath("presets")))
        assert len(experiment_01_profiles(presets, RUNTIME_GC_KEYS)) == 7
        assert comparison_profiles(presets, ("jvm-int",))["jvm-int"].is_file()
        for cpu in (1, 2, 4):
            assert (
                presets / "scenarios" / f"experiment-01-runtime-gc-pilot-cpu{cpu}.yaml"
            ).is_file()

        for name in (
            "one-shot/contracts/service-profile.schema.json",
            "presets/environments/multipass-one-shot.yaml.example",
            "experiment02/funless-compose.yaml",
        ):
            assert assets.joinpath(name).is_file(), name
        for mode in ("calibration", "qualification", "experiment"):
            preset = Path(
                str(assets.joinpath(f"presets/scenarios/one-shot-{mode}.yaml"))
            )
            assert load_scenario(preset).workflow == f"one-shot-{mode}"
        assert (BUILD_CONTEXT / DOCKERFILE).is_file()
        assert MAT_LOCK.is_file() and BASES_LOCK.is_file()
        for probe in ("retry_hint_probe.py", "retry_backoff_burst.py"):
            assert (
                Path(nanolab.__file__).parent / "assets/diagnostics" / probe
            ).is_file()
        listing = CliRunner().invoke(app, ["list"])
        assert listing.exit_code == 0, listing.output
        assert "deployment-lifecycle-container.yaml" in listing.output, listing.output
        scenario = next(
            Path(line)
            for line in listing.output.splitlines()
            if line.endswith("/deployment-lifecycle-container.yaml")
        )
        config = load_scenario(scenario)
        assert config.recipe_profile.is_file()
        inspected = CliRunner().invoke(
            app, ["inspect", "deployment-lifecycle-container.yaml"]
        )
        assert inspected.exit_code == 0, (inspected.output, inspected.exception)
        planned = CliRunner().invoke(
            app,
            [
                "plan",
                "cli-contract-container.yaml",
                "--environment",
                "local.yaml",
                "--only",
                "list-functions",
            ],
        )
        assert planned.exit_code == 0, (planned.output, planned.exception)
        workflows = CliRunner().invoke(app, ["workflows"])
        assert workflows.exit_code == 0 and "validate" in workflows.output, (
            workflows.output
        )
        selected = []

        def choose(*args, **kwargs):
            choices = kwargs["choices"]
            selected.extend(choices)
            return next(
                choice.value
                for choice in choices
                if Path(choice.value).name == "local.yaml"
            )

        environment = NanofaasTUI(choose=choose)._select_environment()
        assert load_environment(environment).provider == "local"
        assert any(choice.value == "setup:azure" for choice in selected)
        for name in NanofaasTUI.SCENARIO_FILES.values():
            assert (scenario.parent / name).is_file(), name
        for stage in ("calibration", "qualification", "pilot"):
            config = load_scenario(
                scenario.parent / f"one-shot-heterogeneous-{stage}.yaml"
            )
            assert config.one_shot is not None
            assert len(config.one_shot.nodes) == 6
            assert config.one_shot.purpose == "scientific-experiment"
        paths = default_tool_paths()
        assert paths.scenarios_dir == scenario.parent
        assert paths.runs_dir == Path.cwd() / "runs", paths
        assert paths.profiles_dir == Path.cwd() / "profiles", paths
        assert paths.scenario_payloads_dir.joinpath("echo-sample.json").is_file()
        paths.runs_dir.mkdir()
        (paths.runs_dir / "receipt.txt").write_text("operator output")
        paths.profiles_dir.mkdir()
        (paths.profiles_dir / "operator.yaml").write_text("operator input")
        custom = Path.cwd() / "environments/local.yaml"
        custom.parent.mkdir()
        custom.write_text("provider: local\n")
        assert NanofaasTUI(choose=choose)._select_environment() == custom

        os.environ["NANOLAB_WORKSPACE"] = str(Path.cwd() / "other-workspace")
        assert default_tool_paths().runs_dir == Path.cwd() / "other-workspace/runs"


if __name__ == "__main__":
    main()
