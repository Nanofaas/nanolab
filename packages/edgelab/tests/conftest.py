"""Shared setup: an isolated workspace, and NanoFaaS sources when they are given."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest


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
        "edgelab.one_shot.infrastructure.host_capacity", lambda: (128, 131072)
    )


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


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Make checkout contracts selectable without excluding pure neighboring tests."""
    for item in items:
        fixtures = getattr(item, "fixturenames", ())
        if "nanofaas_root" in fixtures:
            item.add_marker(pytest.mark.nanofaas)
        if item.get_closest_marker("nanofaas") and _SOURCE is None:
            item.add_marker(
                pytest.mark.skip(reason="NanoFaaS contract requires NANOFAAS_ROOT")
            )
