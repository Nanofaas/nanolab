from pathlib import Path

from nanolab.plans._local_control_plane import jar_path


def test_source_layout_wins_over_stale_jar_in_either_location(tmp_path: Path) -> None:
    project = tmp_path / "platform/control-plane"
    app = project / "app"
    for directory in (project, app):
        artifact = directory / "build/libs/app.jar"
        artifact.parent.mkdir(parents=True)
        artifact.touch()

    (project / "build.gradle").touch()
    assert jar_path(tmp_path) == project / "build/libs/app.jar"
    (app / "build.gradle").touch()
    assert jar_path(tmp_path) == app / "build/libs/app.jar"
