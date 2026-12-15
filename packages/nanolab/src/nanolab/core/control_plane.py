"""Resolve Java control-plane artifacts from the selected NanoFaaS source tree."""

from collections.abc import Callable
from pathlib import Path


def control_plane_project(repo_root: Path) -> Path:
    """Return a relative Gradle project path, even before staging or a build.

    Older revisions build directly under control-plane. Generated artifacts
    can survive a checkout switch, so only inspect the source build script.
    """
    return find_control_plane_project(lambda path: (repo_root / path).is_file())


def find_control_plane_project(is_file: Callable[[Path], bool]) -> Path:
    """Apply the same source marker to a checkout or a git archive."""
    base = Path("platform/control-plane")
    app = base / "app"
    return app if is_file(app / "build.gradle") else base


def control_plane_jar(repo_root: Path, *, build_root: Path | None = None) -> Path:
    """Locate the output in the host stage or on a remote build machine."""
    return (
        (build_root or repo_root)
        / control_plane_project(repo_root)
        / "build/libs/app.jar"
    )
