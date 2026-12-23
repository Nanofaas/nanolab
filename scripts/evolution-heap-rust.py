"""Probe the heap session refusal on the pinned live Rust binary on loopback.

Use an injected discovery adapter because the heap preset only deploys JVM.
The probe never attaches a helper or mounts the Docker socket in the server.
"""

import argparse
import hashlib
import json
import runpy
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from nanolab.tasks.soak.models import Target
from tests.heap_analysis.test_runtime import control_plane_decision, local_session

BINARY = "bfd3ba702b03c468109a9ee334fb9587930c222737d16bb3b81d9f1c1a7d3436"
REVISION = "8a5149a5792c4c0ff04d85323ed312f8402ed0c7"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve(strict=True)
    if hashlib.sha256(binary.read_bytes()).hexdigest() != BINARY:
        raise ValueError("Unexpected Rust binary")
    with tempfile.TemporaryDirectory() as directory:
        server = subprocess.Popen(
            [
                str(binary),
                "--listen=127.0.0.1:28480",
                "--management-listen=127.0.0.1:28481",
                f"--nanofaas.registry.path={directory}/functions.json",
            ],
            cwd=directory,
            stdout=subprocess.DEVNULL,
        )
        try:
            result = observe(server, binary)
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
        print(json.dumps({**result, "reaped": True}, indent=2))


def observe(server, binary):
    def fetch(port, path):
        if server.poll() is not None:
            raise RuntimeError("Rust server exited")
        with urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
            return json.load(response)

    for _ in range(40):
        try:
            if fetch(28481, "/actuator/health/readiness")["status"] == "UP":
                break
        except OSError:
            pass
        time.sleep(0.25)
    else:
        raise RuntimeError("Rust server not ready")
    root = binary.parents[1]
    observe_identity = runpy.run_path(
        str(Path(__file__).with_name("evolution-process-identity.py"))
    )["observe"]
    metadata = observe_identity(root, root / "distribution.json", timeout=3)
    runtime = metadata["sdk"]
    if (
        metadata["pid"] != server.pid
        or metadata["sha256"] != BINARY
        or metadata["source"]["revision"] != REVISION
        or runtime != "rust"
        or metadata["source"]["dirty"] is not False
    ):
        raise ValueError("Unverified implementation")
    target = Target("control-plane", "", server.pid, "", "", runtime)
    with tempfile.TemporaryDirectory() as work:
        session, deployment = local_session(
            Path(work),
            diagnostic_inputs={"roles": {"control-plane": control_plane_decision()}},
        )
        deployment.discover = lambda: (target,)
        try:
            session.observe("before-baseline")
        except RuntimeError as error:
            if (
                str(error) != "no running JVM control plane to analyze"
                or session._helper is not None
            ):
                raise
            diagnostic = str(error)
        else:
            raise RuntimeError("Unexpected heap target admission")
        finally:
            session.close()
    return {
        "scope": "live standalone process with injected discovery, session refusal only",
        "status": "PASS",
        "pid": server.pid,
        "binary_sha256": BINARY,
        "metadata": metadata,
        "diagnostic": diagnostic,
    }


if __name__ == "__main__":
    main()
