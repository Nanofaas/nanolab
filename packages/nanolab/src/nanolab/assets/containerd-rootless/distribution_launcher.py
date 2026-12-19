"""Verify the host-approved platform report before every systemd start."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path


def verify(output: Path, expected: str) -> Path:
    """Accept only the Java JVM layout, with all runtime files accounted for."""
    report = output / "distribution.json"
    if report.is_symlink() or not report.is_file():
        raise ValueError("missing report")
    raw = report.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("report changed")
    servers = [c for c in json.loads(raw)["components"] if c["kind"] == "control-plane"]
    if len(servers) != 1:
        raise ValueError("expected one server")
    server = servers[0]
    if (server["name"], server["sdk"], server["mode"], server["artifact"]) != (
        "control-plane",
        "java",
        "jvm",
        "control-plane/",
    ):
        raise ValueError("expected a Java JVM server")
    directory = output / "control-plane"
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError("unsafe server directory")
    records = server["files"]
    hashes = {item["path"]: item["sha256"] for item in records}
    required = {
        "control-plane/app.jar",
        "control-plane/launch.args",
        "control-plane/jvm.options",
    }
    allowed = required | {"control-plane/config/recipe.yaml"}
    if len(hashes) != len(records) or not required <= hashes.keys() <= allowed:
        raise ValueError("unexpected JVM file list")
    for path in directory.rglob("*"):
        if path.is_symlink() or (path.is_dir() and path != directory / "config"):
            raise ValueError("linked or unexpected JVM path")
        if not path.is_dir() and str(path.relative_to(output)) not in hashes:
            raise ValueError("undeclared runtime file")
    for name, digest in hashes.items():
        path = output / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"invalid JVM file {name}")
        with path.open("rb") as stream:
            checksum = hashlib.sha256()
            while chunk := stream.read(1024 * 1024):
                checksum.update(chunk)
            if checksum.hexdigest() != digest:
                raise ValueError(f"checksum mismatch for {name}")
    if (directory / "launch.args").read_text().splitlines() != ['"-jar"', '"app.jar"']:
        raise ValueError("unexpected Java entry point")
    return directory


def main() -> None:
    """Enter the same rootless network and mount namespaces as the provider."""
    action, output, digest = sys.argv[1:]
    try:
        directory = verify(Path(output), digest)
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise SystemExit(f"invalid distribution: {error}") from error
    if action == "check":
        return
    if action != "run":
        raise SystemExit("expected check or run")
    pid_file = Path(os.environ["XDG_RUNTIME_DIR"]) / "containerd-rootless/child_pid"
    pid = pid_file.read_text().strip()
    if not re.fullmatch("[1-9][0-9]*", pid):
        raise SystemExit("invalid RootlessKit child PID")
    # The mount namespace transition can change the working directory.
    config = (directory / "config/recipe.yaml").as_uri()
    os.execvp(
        "nsenter",
        [
            "nsenter",
            "-t",
            pid,
            "-U",
            "--preserve-credentials",
            "-n",
            "-m",
            "--",
            "java",
            "--enable-native-access=ALL-UNNAMED",
            "-Duser.home=" + os.environ["HOME"],
            f"@{directory / 'jvm.options'}",
            f"-Dspring.config.additional-location=optional:{config}",
            "-jar",
            str(directory / "app.jar"),
        ],
    )


if __name__ == "__main__":
    main()
