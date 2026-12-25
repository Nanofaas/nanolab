import ast
import importlib
import inspect
import re
from pathlib import Path

import yaml

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
NANOLAB_ROOT = Path(__file__).resolve().parents[1]
DOCS = (WORKSPACE_ROOT / "README.md", NANOLAB_ROOT / "README.md")
COMMAND_PREFIX = "NANOFAAS_ROOT=/path/to/nanofaas uv run --package nanolab nanolab"


def test_product_docs_use_the_standalone_command_surface() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in DOCS)

    assert f"{COMMAND_PREFIX} plan" in text
    assert f"{COMMAND_PREFIX} run" in text
    assert (
        "packages/nanolab/src/nanolab/assets/presets/environments/multipass.yaml"
        in text
    )
    assert (
        "packages/nanolab/src/nanolab/assets/presets/environments/external.yaml.example"
        in text
    )
    assert "scripts/controlplane.sh" not in text
    for legacy in (
        "--saved-profile",
        "cli-test",
        "e2e run",
        "loadtest run",
        "--profile core",
    ):
        assert legacy not in text


def test_nanolab_readme_describes_the_adapted_tui_surface() -> None:
    text = (NANOLAB_ROOT / "README.md").read_text(encoding="utf-8")

    assert f"{COMMAND_PREFIX} tui" in text
    for section in ("Validation", "CLI", "Load Testing", "Tools"):
        assert section in text
    assert "branded header" in text
    assert "live workflow" in text
    assert "`l`" in text
    for removed_menu in (
        "Build menu",
        "Environment menu",
        "Catalog menu",
        "saved-profile menu",
        "image-publishing menu",
    ):
        assert removed_menu not in text


def test_nanolab_readme_documents_local_handler_envelope_validation() -> None:
    text = (NANOLAB_ROOT / "README.md").read_text(encoding="utf-8")

    assert (f"{COMMAND_PREFIX} run handler-envelope-container.yaml") in text
    assert "public handler envelope" in text
    assert "functions, Compose project, and registry" in text


def test_workspace_readme_documents_local_sonarqube_analysis() -> None:
    text = (WORKSPACE_ROOT / "README.md").read_text(encoding="utf-8")

    for phrase in (
        "./scripts/sonar.sh",
        "./scripts/sonar.sh --rm",
        "./scripts/sonar.sh --dry-run",
        "sonar-scanner",
        "127.0.0.1:9000",
        "packages/nanolab/src",
        "packages/tui-toolkit/src",
        ".scannerwork/issues.json",
    ):
        assert phrase in text


def test_nanolab_readme_explains_provider_setup_entries() -> None:
    text = (NANOLAB_ROOT / "README.md").read_text(encoding="utf-8")
    marker = "When only the provider templates are present"
    assert marker in text
    setup_block = (
        marker + text.split(marker, maxsplit=1)[1].split("\n\n", maxsplit=1)[0]
    )

    for phrase in (
        "Azure (setup required)",
        "Proxmox (setup required)",
        ".yaml.example",
        "azure.yaml",
        "proxmox.yaml",
        "The TUI never loads or executes",
        "provider values and configuration",
        "external authentication",
        "az login",
        "password_env",
        "environment variable",
        "Do not store secrets in YAML",
        "writes no files",
        "starts no workflow",
    ):
        assert phrase in setup_block


def test_readme_quotes_the_nanofaas_commit_ci_actually_pins() -> None:
    """Each checkout in the CI section must name its own pinned revision."""
    github = WORKSPACE_ROOT / ".github"
    action = yaml.safe_load(
        (github / "actions/setup-workspace/action.yml").read_text(encoding="utf-8")
    )
    workflow = yaml.safe_load((github / "workflows/ci.yml").read_text(encoding="utf-8"))
    sha = workflow["env"]["NANOFAAS_PLATFORM_REV"]
    assert re.fullmatch(r"[0-9a-f]{40}", sha)
    refs = {
        step["with"]["repository"]: step["with"]["ref"]
        for step in action["runs"]["steps"]
        if "repository" in step.get("with", {})
    }
    assert refs == {
        "Nanofaas/nanofaas": "${{ env.NANOFAAS_PLATFORM_REV }}",
        "Nanofaas/nanofaas-control-plane-java": "${{ steps.pins.outputs.java }}",
        "Nanofaas/nanofaas-functions": "${{ steps.pins.outputs.functions }}",
    }
    for job in ("checks", "smoke", "plans"):
        assert any(
            step.get("with", {}).get("checkout-nanofaas")
            for step in workflow["jobs"][job]["steps"]
        )
    readme = (WORKSPACE_ROOT / "README.md").read_text(encoding="utf-8")
    # The CI section itself, not just any paragraph: it once named a stale pin
    # while another section quoted the right one.
    ci_gate = readme.split("## CI gate", 1)[1].split("\n## ", 1)[0]
    assert "NANOFAAS_CHECKOUT_TOKEN" not in ci_gate
    assert f"`Nanofaas/nanofaas` at `{sha}`" in " ".join(ci_gate.split())
    assert set(re.findall(r"\b[0-9a-f]{40}\b", ci_gate)) == {sha}


def _documented_calls() -> list[tuple[str, ast.Call, dict[str, object]]]:
    text = (WORKSPACE_ROOT / "docs/python-api.md").read_text()
    calls, names = [], {}
    for block in re.findall(r"```python\n(.*?)```", text, re.DOTALL):
        tree = ast.parse(block)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = importlib.import_module(node.module or "")
                names |= {a.name: getattr(module, a.name) for a in node.names}
        calls += [
            (node.func.id, node, names)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in names
        ]
    return calls


def test_documented_python_calls_match_the_installed_signatures():
    calls = _documented_calls()
    assert {"check_run", "run_and_record"} <= {name for name, *_ in calls}
    for name, call, names in calls:
        inspect.signature(names[name]).bind(  # type: ignore[arg-type]
            *call.args, **{k.arg: k.value for k in call.keywords if k.arg}
        )
