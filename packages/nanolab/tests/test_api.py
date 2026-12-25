"""The interface that packages outside NanoLab build on."""

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

SNAPSHOT = Path(__file__).parent / "fixtures/api-signatures.json"


def signatures(module: ModuleType) -> dict:
    """Describe each exported name; a module by its own public names."""

    def describe(value):
        if isinstance(value, ModuleType):
            return sorted(name for name in vars(value) if name[0] != "_")
        # An object used as default prints its address or the terminal width,
        # and a set prints in a different order in every process.
        text = re.sub(r"= <[^>]*>", "= <object>", str(inspect.signature(value)))
        return re.sub(
            r"(?<=frozenset\(\{)[^}]*",
            lambda found: ", ".join(sorted(found[0].split(", "))),
            text,
        )

    return {name: describe(getattr(module, name)) for name in module.__all__}


def test_api_names_and_signatures_are_the_agreed_ones():
    import nanolab.api
    import nanolab.api.presentation

    assert {
        module.__name__: signatures(module)
        for module in (nanolab.api, nanolab.api.presentation)
    } == json.loads(SNAPSHOT.read_text())


def test_the_runtime_api_does_not_load_the_terminal_interface():
    code = "import nanolab.api, sys; sys.exit('nanolab.tui' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
