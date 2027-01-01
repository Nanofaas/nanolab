import base64
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from nanolab.application.azure import VmInUseError, azure_vm_lock
from nanolab.application.inputs import load_environment
from nanolab.assets.diagnostics import distribution_qr as probe
from nanolab.assets.diagnostics import qr_probe
from nanolab.distribution import qualification as q
from nanolab.tasks.recipes.workflow import (
    RecipeComponent,
    RecipeDistribution,
    RecipeImage,
)
from nanolab.workspace.paths import discover_tool_root

SERVER = "sha256:" + "a" * 64
FUNCTION = "sha256:" + "b" * 64


@pytest.fixture
def spot():
    return load_environment(
        discover_tool_root() / "environments/azure-qualification-spot.yaml.example"
    )


def test_worker_guard(spot):
    assert q.validate_worker(spot, "amd64") == "stack"
    assert q.validate_worker(spot, "arm64") == "arm-builder"
    spot.roles["stack"].host = "existing"
    with pytest.raises(ValueError, match="managed"):
        q.validate_worker(spot, "amd64")
    spot.azure.priority = "Regular"
    with pytest.raises(ValueError, match="Spot"):
        q.validate_worker(spot, "arm64")


def test_worker_lock_follows_the_actual_vm_across_configurations(spot):
    other = spot.model_copy(deep=True)
    other.roles["stack"].name = "another-stack"
    other.roles["arm-builder"].name = spot.roles["arm-builder"].name.upper()
    other.azure.resource_group = spot.azure.resource_group.upper()
    with azure_vm_lock(spot, "arm-builder"):
        with (
            pytest.raises(VmInUseError),
            azure_vm_lock(other, "arm-builder"),
        ):
            pytest.fail("A shared ARM worker must be exclusive")
        with (
            pytest.raises(VmInUseError),
            azure_vm_lock(other, "stack", "loadgen", "arm-builder"),
        ):
            pytest.fail("Teardown must respect an active qualification")
        # No partial lock remains after the multi-worker acquisition fails.
        with azure_vm_lock(other, "stack"), azure_vm_lock(spot, "stack"):
            other.azure.resource_group = "separate-group"
            with azure_vm_lock(other, "arm-builder"):
                pass
    with azure_vm_lock(spot, "arm-builder"):
        pass


@pytest.mark.parametrize("failure", [None, "copy", "identity", "occupied"])
def test_worker_lifetime_and_receipt(spot, tmp_path, monkeypatch, failure):
    def component(kind, name, image, mode):
        return RecipeComponent(
            kind,
            name,
            "rust",
            mode,
            RecipeImage(name, image, "built", None),
            None,
            None,
        )

    verified = RecipeDistribution(
        tmp_path / "not-read-again.json",
        "sha",
        "test",
        None,
        (),
        (
            component("control-plane", "control-plane", SERVER, "rust"),
            component("function", "qr-code", FUNCTION, "container"),
        ),
    )
    events = []
    uploaded = set()

    @contextmanager
    def roles(_provider, entries, **_kwargs):
        assert entries[0].role == "arm-builder"
        assert entries[0].request.azure_priority == "Spot"
        events.append("created")
        try:
            yield
        finally:
            events.append("released")

    def save(argv, **_kwargs):
        assert argv[:3] == ["docker", "image", "save"] and argv[-2:] == [
            SERVER,
            FUNCTION,
        ]
        Path(argv[4]).write_bytes(b"archive")

    def upload(_provider, _request, local, remote):
        assert local.is_file() and local.name == remote.name
        if failure == "copy":
            raise RuntimeError("copy failed")
        uploaded.add(remote.name)

    def execute(_provider, _request, argv):
        if argv[0] == "docker":
            assert argv[1] == "load"
            assert Path(argv[-1]).name in uploaded
            return ""
        assert argv[:2] == ("python3", "-I")
        assert {"qr_probe.py", Path(argv[2]).name, Path(argv[6]).name} <= uploaded
        assert argv[3:6] == ("arm64", SERVER, FUNCTION)
        assert argv[-2] == qr_probe.MEASURED_PNG_SHA256
        return json.dumps(
            {
                "architecture": "arm64",
                "controlPlaneId": SERVER,
                "functionId": SERVER if failure == "identity" else FUNCTION,
                "smoke": "passed",
                "pngSha256": argv[-2],
            }
        )

    monkeypatch.setattr(q, "provider_for", lambda *_: object())
    monkeypatch.setattr(q, "vm_exists", lambda *_: failure == "occupied")
    monkeypatch.setattr(q, "provision_roles", roles)
    monkeypatch.setattr(q, "remote_command", execute)
    monkeypatch.setattr(q, "transfer_to", upload)
    monkeypatch.setattr(q, "subprocess", SimpleNamespace(run=save))
    if failure:
        with pytest.raises((RuntimeError, ValueError), match=r"copy|differs|existing"):
            q.qualify_images(verified, "rust", "arm64", spot, 0)
    else:
        assert (
            q.qualify_images(verified, "rust", "arm64", spot, 0)["provider"] == "azure"
        )
    assert events == ([] if failure == "occupied" else ["created", "released"])


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (None, None),
        ("invalid", "Invalid QR"),
        ("register", "registration"),
        ("wrong-id", "Unexpected worker"),
        ("wrong-host", "native"),
        ("exited", "exited 1"),
        ("public", "port binding"),
    ],
)
def test_probe_validates_each_response_and_cleans_up(monkeypatch, failure, message):
    released = []
    calls = []

    def docker(*args):
        if args[:2] == ("image", "inspect"):
            return "linux|arm64|" + ("bad" if failure == "wrong-id" else args[-1])
        if args[:2] == ("network", "create"):
            return "owned"
        if args[0] == "create":
            assert "--pull=never" in args
            return args[-1] + "-container"
        if args[0] == "inspect":
            if failure == "exited" and args[-1] == SERVER + "-container":
                return "exited 1 {}"
            host = "0.0.0.0" if failure == "public" else "127.0.0.1"
            return "running 0 " + json.dumps(
                {"8080/tcp": [{"HostIp": host, "HostPort": "12345"}]}
            )
        if args[0] == "rm" or args[:2] == ("network", "rm"):
            released.append(args[-1])
        return ""

    png = (
        b"\x89PNG\r\n\x1a\n"
        + bytes(4)
        + b"IHDR"
        + b"\x00\x00\x04\x00" * 2
        + b"IDAT"
        + bytes(4)
        + b"IEND\xaeB\x60\x82"
    )

    def call(url, **kwargs):
        if not kwargs.get("method"):
            return 200, b"", {}, None
        if not url.endswith(":invoke"):
            return 500 if failure == "register" else 201, b"", {}, None
        calls.append(url)
        body = json.dumps(
            {
                "status": "success",
                "statusCode": 200,
                "encoding": "base64",
                "output": base64.b64encode(png).decode(),
                "headers": {"Content-Type": "image/png"},
            }
        ).encode()
        return 200, b"{}" if failure == "invalid" and len(calls) > 1 else body, {}, None

    monkeypatch.setattr(probe, "docker", docker)
    monkeypatch.setattr(qr_probe, "call", call)
    if failure == "exited":
        monkeypatch.setattr(
            probe.time, "sleep", lambda _: pytest.fail("Waited on a dead container")
        )
    monkeypatch.setattr(
        probe.platform,
        "machine",
        lambda: "x86_64" if failure == "wrong-host" else "aarch64",
    )
    args = (
        "arm64",
        SERVER,
        FUNCTION,
        b'{"size":1024,"text":"test"}',
        hashlib.sha256(png).hexdigest(),
        3,
    )
    if failure:
        with pytest.raises((RuntimeError, ValueError), match=message):
            probe.qualify(*args)
    else:
        result = probe.qualify(*args)
        assert len(calls) == 4 and result["benchmark"]["requests"] == 3
    assert released == (
        []
        if failure in ("wrong-id", "wrong-host")
        else [SERVER + "-container", FUNCTION + "-container", "owned"]
    )
