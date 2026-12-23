"""Ordinary input and planning operations do not load experiment execution code."""

import subprocess
import sys

import pytest

_GUARD = """
import importlib.abc
import sys
from pathlib import Path
class RejectExperiments(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        forbidden = (
            "nanolab.tasks.soak", "nanolab.tasks.one_shot",
            "nanolab.tasks.heap_analysis", "nanolab.plans.soak",
            "nanolab.plans.one_shot", "nanolab.plans.heap_analysis",
            "nanolab.one_shot",
        )
        if fullname.startswith(forbidden):
            raise AssertionError("Unexpected experiment execution import: " + fullname)
sys.meta_path.insert(0, RejectExperiments())
"""


@pytest.mark.parametrize(
    "operation",
    [
        "from nanolab.application.inputs import load_scenario, load_environment\n"
        "scenario = load_scenario(Path('deployment-lifecycle-container.yaml'))\n"
        "assert scenario.workflow == 'validate'\n"
        "assert load_environment(None).provider == 'local'\n",
        "from nanolab.plans.dispatch import build_scenario_workflow\n"
        "assert callable(build_scenario_workflow)\n",
        "from nanolab.runner import default_run_dir\n"
        "assert default_run_dir(None, 'loadtest', Path('/unused'))"
        ".parent == Path('/unused')\n",
    ],
)
def test_common_operations_do_not_import_experiment_execution(operation):
    result = subprocess.run(
        [sys.executable, "-c", _GUARD + operation],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_guard_detects_an_experiment_import():
    result = subprocess.run(
        [sys.executable, "-c", _GUARD + "import nanolab.tasks.soak"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Unexpected experiment execution import: nanolab.tasks.soak" in result.stderr
