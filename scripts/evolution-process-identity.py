#!/usr/bin/env python3
"""Read a live owned CLI server's executable/JAR identity from Linux procfs.

The distribution must already pass NanoLab's trusted-profile verification.
This observer never starts, signals or reconfigures a process.
"""

import argparse
import hashlib
import json
import time
from pathlib import Path


def observe(workspace: Path, report: Path, timeout: float = 30) -> dict:
    """Require a live process whose exact server artifact matches the report."""
    distribution = json.loads(report.read_text())
    component = next(
        c for c in distribution["components"] if c["kind"] == "control-plane"
    )
    java = component["sdk"] == "java"
    filename = "app.jar" if java else "nanofaas-control-plane"
    expected = next(
        f["sha256"]
        for f in component["files"]
        if f["path"] == f"control-plane/{filename}"
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for process in Path("/proc").glob("[0-9]*"):
            try:
                argv = (
                    process.joinpath("cmdline")
                    .read_bytes()
                    .decode()
                    .strip("\0")
                    .split("\0")
                )
                index = argv.index("-jar") + 1 if java else 0
                artifact = Path(argv[index])
                if (
                    artifact.name != filename
                    or artifact.parent.name != "control-plane"
                    or not artifact.is_relative_to(workspace)
                ):
                    continue
                executable = process.joinpath("exe").resolve(strict=True)
                if not java and executable != artifact:
                    raise ValueError("Live executable differs from launch artifact")
                actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
                if actual != expected:
                    raise ValueError(
                        "Live server artifact differs from verified distribution"
                    )
                return {
                    "status": "PASS",
                    "pid": int(process.name),
                    "argv": argv,
                    "executable": str(executable),
                    "server_artifact": str(artifact),
                    "sha256": actual,
                    "source": component["source"],
                    "sdk": component["sdk"],
                    "distribution": str(report),
                }
            except (OSError, UnicodeDecodeError, IndexError):
                continue
            except ValueError as error:
                if str(error).startswith("Live "):
                    raise
                # Most processes have no -jar argument.
        time.sleep(0.2)
    raise TimeoutError("No live owned server identity was observable")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("distribution", type=Path)
    args = parser.parse_args()
    print(json.dumps(observe(args.workspace.resolve(), args.distribution), indent=2))
