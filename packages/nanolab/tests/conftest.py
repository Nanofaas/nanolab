from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from functools import cache
from pathlib import Path

import pytest
import yaml
from sonata_engine.workflow.events import WorkflowEvent

from nanolab.release.versioning import read_project_version

# Typer force-enables Rich terminal rendering (ANSI highlighting of option-like
# tokens such as "--provision") whenever GITHUB_ACTIONS/FORCE_COLOR/PY_COLORS is
# set, even though CliRunner's output stream isn't a real TTY. That splits the
# plain-text error substrings CLI tests assert on. Disable it for the whole
# suite so results don't depend on which CI system runs them.
os.environ.setdefault("_TYPER_FORCE_DISABLE_TERMINAL", "1")


class FakeSink:
    """Shared test double for WorkflowSink — records emitted events and status calls."""

    def __init__(self) -> None:
        self.events: list[WorkflowEvent] = []
        self.status_events: list[tuple[str, str]] = []

    def emit(self, event: WorkflowEvent) -> None:
        self.events.append(event)

    @contextmanager
    def status(self, label: str):
        self.status_events.append(("start", label))
        try:
            yield
        finally:
            self.status_events.append(("end", label))


@pytest.fixture(autouse=True)
def isolated_operator_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep default run outputs away from the checkout and operator credentials.

    Host locks go there too: a kept or failed test run must not leave a record
    that refuses the operator's next real run.
    """
    monkeypatch.setenv("NANOLAB_WORKSPACE", str(tmp_path / "operator"))
    monkeypatch.setattr(
        "nanolab.core.locks.gettempdir", lambda: str(tmp_path / "locks")
    )


@pytest.fixture
def simulated_one_shot_host(monkeypatch):
    """Keep fake VM workflows independent of the runner's CPUs and free RAM."""
    monkeypatch.setattr(
        "nanolab.one_shot.infrastructure.host_capacity", lambda: (128, 131072)
    )


@pytest.fixture
def fake_sink() -> FakeSink:
    return FakeSink()


@cache
def historical_recipes() -> Path:
    """Materialize test inputs in the temporary source fixture, never in the wheel."""
    from nanolab.images.plan import build_image_plan
    from nanolab.release.recipe import _component, _control, release_modules

    tree = source_contract_root()
    root = tree.parent / "legacy-recipes"
    root.mkdir()
    modules = release_modules(tree)
    profiles = []
    for arch in ("amd64", "arm64"):
        plan = build_image_plan(tree, "v0.22.0", architectures=(arch,))
        for flavor in ("default", "jvm", "native"):
            cells = [cell for cell in plan.cells if cell.flavor == flavor]
            name = f"release-{arch}-{flavor}"
            components: dict[str, list[dict]] = {"functions": [], "services": []}
            for cell in cells:
                if cell.target.name != "control-plane":
                    field, item = _component(cell)
                    components[field].append(item)
            for items in components.values():
                items.sort(key=lambda item: (item["name"], item["sdk"]))
            data = {
                "schemaVersion": 2,
                "name": name,
                "registry": {"repository": plan.registry, "tag": cells[0].tag},
                "controlPlane": _control(flavor, modules),
                **components,
            }
            profiles.append(data)
            (root / f"{name}.yaml").write_text(yaml.safe_dump(data))
    # Independent reference from NanoLab 4ede8708, sorted by filename and (name, sdk).
    digest = hashlib.sha256(json.dumps(profiles, sort_keys=True).encode()).hexdigest()
    assert digest == "fa7e0aad27c797b672aebb37850547f53d07f27b9789580138dcc39bcc24ca6b"
    return root


@pytest.fixture
def canonical_release_configs(tmp_path: Path, nanofaas_root: Path) -> tuple[Path, Path]:
    """Return the (scenario, environment) pair the release preflight accepts.

    Both files are written into tmp_path. Every value here is pinned by
    `validate_release_environment` and by the canonical policy check in
    `build_release_request`, so it lives in one place.
    """
    # The bundled preset itself, with only the version it must name changed:
    # its example version is whatever was current when it was written.
    from nanolab.workspace.paths import discover_tool_root

    preset = yaml.safe_load(
        (discover_tool_root() / "scenarios/release.yaml").read_text(encoding="utf-8")
    )
    preset["release"]["version"] = f"v{read_project_version(nanofaas_root)}"
    shutil.copytree(historical_recipes(), tmp_path / "recipes")
    scenario = tmp_path / "release.yaml"
    scenario.write_text(yaml.safe_dump(preset), encoding="utf-8")
    (tmp_path / "autoscaling-cycle-k8s.yaml").write_text(
        "workflow: loadtest\nfunctions: [word-stats-java]\n", encoding="utf-8"
    )
    environment = tmp_path / "environment.yaml"
    environment.write_text(
        yaml.safe_dump(
            {
                "provider": "azure",
                "roles": {
                    "stack": {"name": "nanofaas-azure-release", "disk": "128G"},
                    "loadgen": {
                        "name": "nanofaas-azure-release-loadgen",
                        "disk": "30G",
                    },
                    "arm-builder": {
                        "name": "nanofaas-azure-release-arm",
                        "disk": "64G",
                    },
                },
                "azure": {
                    "resource_group": "nanofaas-rg",
                    "location": "westeurope",
                    "vm_size": "Standard_D8s_v5",
                    "loadgen_vm_size": "Standard_D2s_v5",
                    "arm_vm_size": "Standard_D8ps_v5",
                    "image_urn": "Canonical:ubuntu-24_04-lts:server:24.04.202607140",
                    "arm_image_urn": "Canonical:ubuntu-24_04-lts:server-arm64:"
                    "24.04.202607140",
                    "operator_source_cidr": "8.8.8.8/32",
                },
            }
        ),
        encoding="utf-8",
    )
    return scenario, environment


class RejectingProvider:
    """A VM provider whose every method fails: proves a path stayed offline."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        def reject(*_args, **_kwargs):
            self.calls.append(name)
            raise AssertionError(f"cloud provider called: {name}")

        return reject


def _require_checkout(value: str) -> Path:
    if not value.strip():
        raise RuntimeError("NANOFAAS_ROOT must point to a nanoFaaS checkout")
    root = Path(value).expanduser().resolve()
    missing = [
        marker
        for marker in ("build.gradle", "settings.gradle")
        if not (root / marker).is_file()
    ]
    if missing:
        raise RuntimeError(
            f"NANOFAAS_ROOT is not a nanoFaaS checkout; missing: {', '.join(missing)}"
        )
    return root


# The checkout the operator pointed at, and the extraction the suite reads.
_CHECKOUT: Path | None = None
_SOURCE: Path | None = None


def pytest_configure(config: pytest.Config) -> None:
    """Repoint NANOFAAS_ROOT at `git archive` output before any test module loads.

    Release planning derives from the guarded commit, so the suite must exercise
    the same bytes. Reading the checkout instead made results depend on the
    developer's working tree: ignored build output left behind by a branch switch
    invented phantom image targets and failed 134 tests, which is exactly the
    defect the release preflight now prevents. Test modules capture NANOFAAS_ROOT
    into constants at import, and pytest_configure runs before collection, so
    swapping it here fixes every one of them at once.

    `nanofaas_checkout` still hands out the real repository for the few tests that
    need git itself.
    """
    config.addinivalue_line(
        "markers", "nanofaas: contract requiring an explicit NanoFaaS checkout"
    )
    if not os.environ.get("NANOFAAS_ROOT", "").strip():
        return
    from nanolab.release.build import extract_commit_tree

    global _CHECKOUT, _SOURCE
    _CHECKOUT = _require_checkout(os.environ.get("NANOFAAS_ROOT", ""))
    head = subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=_CHECKOUT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # .resolve(): mkdtemp hands back /var/... which is a symlink to /private/var,
    # and the catalog resolves the paths it discovers -- an unresolved root makes
    # every example_dir comparison fail on macOS.
    _SOURCE = extract_commit_tree(
        _CHECKOUT,
        head,
        Path(tempfile.mkdtemp(prefix="nanofaas-source-")).resolve() / "tree",
    )
    os.environ["NANOFAAS_ROOT"] = str(_SOURCE)


def pytest_unconfigure(config: pytest.Config) -> None:
    del config
    if _SOURCE is not None:
        shutil.rmtree(_SOURCE.parent, ignore_errors=True)
    if _CHECKOUT is not None:
        os.environ["NANOFAAS_ROOT"] = str(_CHECKOUT)


@pytest.fixture(scope="session")
def nanofaas_root() -> Path:
    """Return the commit the suite plans from, materialized by `git archive`."""
    if _SOURCE is None:
        pytest.skip("NanoFaaS contract requires NANOFAAS_ROOT")
    return _SOURCE


@pytest.fixture(scope="session")
def control_plane_dir(nanofaas_root: Path) -> Path:
    """Check the planned Gradle outputs against the project's JVM Dockerfile."""
    base = nanofaas_root / "platform/control-plane"
    (project,) = [p for p in (base, base / "app") if (p / "Dockerfile").is_file()]
    return project.relative_to(nanofaas_root)


@pytest.fixture(scope="session")
def nanofaas_checkout() -> Path:
    """Return the real git repository, for the few tests that need git itself."""
    if _CHECKOUT is None:
        pytest.skip("NanoFaaS contract requires NANOFAAS_ROOT")
    return _CHECKOUT


def source_contract_root() -> Path:
    """Require source before importing a module that derives checkout constants."""
    value = os.environ.get("NANOFAAS_ROOT", "").strip()
    if not value:
        pytest.skip("NanoFaaS contract requires NANOFAAS_ROOT", allow_module_level=True)
    return _require_checkout(value)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Make checkout contracts selectable without excluding pure neighboring tests."""
    for item in items:
        fixtures = getattr(item, "fixturenames", ())
        if "nanofaas_root" in fixtures or "nanofaas_checkout" in fixtures:
            item.add_marker(pytest.mark.nanofaas)
        if item.get_closest_marker("nanofaas") and _SOURCE is None:
            item.add_marker(
                pytest.mark.skip(reason="NanoFaaS contract requires NANOFAAS_ROOT")
            )


def captured_release_tree(
    repo_root: Path, _commit: str, destination: Path, *, archive_destination: Path
) -> Path:
    """Export the fixture's real HEAD when its guarded identity is a stub."""
    from nanolab.release.build import extract_commit_tree

    if (repo_root / ".git").exists():
        commit = subprocess.run(
            ("git", "rev-parse", "HEAD"),
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return extract_commit_tree(
            repo_root, commit, destination, archive_destination=archive_destination
        )
    archive_destination.parent.mkdir(parents=True, exist_ok=True)
    archive_destination.write_bytes(b"fixture archive")
    shutil.copytree(repo_root, destination, dirs_exist_ok=True, symlinks=True)
    return destination
