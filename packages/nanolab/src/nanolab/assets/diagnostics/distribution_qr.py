"""One loopback-only QR qualification on a native Docker worker. Stdlib only."""

import hashlib
import json
import math
import platform
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

if __package__:
    from nanolab.assets.diagnostics import qr_probe
else:
    # Under python -I the verified sibling module is outside sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import qr_probe


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


def start(stack, network, alias, image, *options):
    container = docker(
        "create",
        "--pull=never",
        "--network",
        network,
        "--network-alias",
        alias,
        *options,
        image,
    )
    stack.callback(docker, "rm", "-fv", container)
    docker("start", container)
    return container


def ready(container, path):
    """Read status and port together, including when the container already exited."""
    deadline = time.monotonic() + 120
    fields = "{{.State.Status}} {{.State.ExitCode}} {{json .NetworkSettings.Ports}}"
    while time.monotonic() < deadline:
        state, code, ports = docker(
            "inspect", "--type", "container", "--format", fields, container
        ).split(" ", 2)
        if state != "running":
            raise RuntimeError(
                f"Container {container[:12]} failed before readiness ({state} {code})"
            )
        bindings = json.loads(ports).get("8080/tcp") or []
        if len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
            raise ValueError(f"Unexpected port binding for {container[:12]}")
        url = f"http://127.0.0.1:{bindings[0]['HostPort']}{path}"
        status, _, _, _ = qr_probe.call(url, timeout=2)
        if status == 200:
            return url
        time.sleep(0.5)
    raise RuntimeError(f"Readiness timeout for {container[:12]} on {path}")


@contextmanager
def docker_pair(arch, server, function):
    """Run only the verified images, and remove everything this probe created."""
    native = {"amd64": ("x86_64", "amd64"), "arm64": ("arm64", "aarch64")}[arch]
    if platform.machine().lower() not in native:
        raise ValueError(f"Qualification needs a native {arch} worker")
    for image in (server, function):
        identity = docker(
            "image", "inspect", "--format", "{{.Os}}|{{.Architecture}}|{{.Id}}", image
        )
        if identity != f"linux|{arch}|{image}":
            raise ValueError(f"Unexpected worker image {image}")
    with ExitStack() as stack:
        network = docker("network", "create", "nanolab-qr-" + uuid.uuid4().hex)
        stack.callback(docker, "network", "rm", network)
        publish = ("-p", "127.0.0.1::8080")
        worker = start(
            stack,
            network,
            "worker",
            function,
            *publish,
            "-e",
            "PORT=8080",
            "-e",
            "CALLBACK_URL=http://server:8080/v1/internal/executions",
        )
        control = start(
            stack,
            network,
            "server",
            server,
            *publish,
            "-e",
            "NANOFAAS_REGISTRY_PATH=/tmp/functions.json",
        )
        ready(worker, "/health")
        yield ready(control, "/v1/functions")


def qualify(arch, server, function, payload, expected, requests) -> dict:
    headers = {"Content-Type": "application/json"}
    body = qr_probe.invocation_body(payload)
    check = {
        "extractor": "nanofaas-envelope",
        "size": json.loads(payload)["size"],
        "pngSha256": expected,
    }

    with docker_pair(arch, server, function) as api:
        spec = {
            "name": "qr-code",
            "image": "qr-code",
            "executionMode": "EXTERNAL",
            "endpointUrl": "http://worker:8080/invoke",
            "maxRetries": 0,
            "timeoutMs": 30000,
        }
        status, _, _, error = qr_probe.call(
            api,
            method="POST",
            body=json.dumps(spec).encode(),
            headers=headers,
            timeout=30,
        )
        if status != 201:
            raise RuntimeError(f"QR registration failed: {error or status}")

        digest = hashlib.sha256(qr_probe.invoke_qr(api, body, check)).hexdigest()
        result = {
            "smoke": "passed",
            "pngSha256": digest,
            "controlPlaneId": server,
            "functionId": function,
            "architecture": arch,
        }
        if requests:
            check["pngSha256"] = digest
            samples = []
            begin = time.perf_counter()
            for _ in range(requests):
                before = time.perf_counter()
                qr_probe.invoke_qr(api, body, check)
                samples.append(1000 * (time.perf_counter() - before))
            elapsed = time.perf_counter() - begin
            samples.sort()
            result["benchmark"] = {
                "requests": requests,
                "concurrency": 1,
                "correctPerSecond": requests / elapsed,
                "p50Ms": samples[math.ceil(0.5 * requests) - 1],
                "p95Ms": samples[math.ceil(0.95 * requests) - 1],
            }
        return result


if __name__ == "__main__":
    arch, server, function, source, expected, requests = sys.argv[1:]
    print(
        json.dumps(
            qualify(
                arch,
                server,
                function,
                Path(source).read_bytes(),
                None if expected == "-" else expected,
                int(requests),
            )
        )
    )
