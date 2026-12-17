import re
from pathlib import Path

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
    """The README's CI section and the composite action must name one commit.

    They drifted two commits apart before this test existed: the action is
    what runs, the README is what a reader believes, and nothing tied them
    together.
    """
    action = (
        WORKSPACE_ROOT / ".github" / "actions" / "setup-workspace" / "action.yml"
    ).read_text(encoding="utf-8")
    pinned = re.search(r"^\s*ref:\s*([0-9a-f]{40})\s*$", action, re.MULTILINE)

    assert pinned is not None, "setup-workspace pins nanoFaaS by full commit sha"
    repository = re.search(r"^\s*repository:\s*(\S+)\s*$", action, re.MULTILINE)
    assert repository is not None
    readme = (WORKSPACE_ROOT / "README.md").read_text(encoding="utf-8")
    # The CI section itself, not just any paragraph: it once named a stale pin
    # while another section quoted the right one.
    ci_gate = readme.split("## CI gate", 1)[1].split("\n## ", 1)[0]
    assert f"`{repository.group(1)}`" in ci_gate
    assert "NANOFAAS_CHECKOUT_TOKEN" not in ci_gate
    assert set(re.findall(r"\b[0-9a-f]{40}\b", ci_gate)) == {pinned.group(1)}
