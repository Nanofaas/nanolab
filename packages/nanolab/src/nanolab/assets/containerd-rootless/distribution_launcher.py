"""Verify the host-approved platform report before every systemd start."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

_RUST_BINARY = "nanofaas-control-plane"
_RUST_MANIFEST = "artifact-manifest.json"
_RUST_ARGS = "launch-args.json"
_IMAGE_ARGS = "rootfs/app/launch-args.json"


def _verify_files(directory: Path, mode: str, records: list[dict]) -> dict[str, str]:
    hashes = {}
    for item in records:
        name = item["path"]
        if not isinstance(name, str) or not name.startswith("control-plane/"):
            raise ValueError("invalid server file path")
        hashes[name.removeprefix("control-plane/")] = item["sha256"]
    if mode == "rust":
        required = {
            _RUST_BINARY,
            _RUST_MANIFEST,
            ".dockerignore",
            _IMAGE_ARGS,
            "rootfs/bin/nanofaas",
            "rootfs/etc/ssl/certs/ca-certificates.crt",
        }
        optional = {_RUST_ARGS}
        library = r"rootfs/(?:usr/)?lib(?:64)?/(?:[A-Za-z0-9_-]+/)?[A-Za-z0-9_+-][A-Za-z0-9_.+-]*\.so(?:\.\d+)*"
    else:
        required = (
            {"app.jar", "launch.args", "jvm.options"}
            if mode == "jvm"
            else {"application"}
        )
        optional = {"config/recipe.yaml"}
        library = r"[A-Za-z0-9_+-][A-Za-z0-9_.+-]*\.so" if mode == "native" else None
    extra = hashes.keys() - required - optional
    if (
        len(hashes) != len(records)
        or not required <= hashes.keys()
        or any(not library or not re.fullmatch(library, name) for name in extra)
    ):
        raise ValueError("unexpected runtime file list")

    directories = {parent for name in hashes for parent in Path(name).parents}
    if mode == "rust":
        directories.add(Path("rootfs/data"))
    for path in directory.rglob("*"):
        relative = path.relative_to(directory)
        if path.is_symlink() or (path.is_dir() and relative not in directories):
            raise ValueError("linked or unexpected runtime path")
        if not path.is_dir() and str(relative) not in hashes:
            raise ValueError("undeclared runtime file")
    for name, digest in hashes.items():
        path = directory / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"invalid runtime file {name}")
        with path.open("rb") as stream:
            checksum = hashlib.sha256()
            while chunk := stream.read(1024 * 1024):
                checksum.update(chunk)
            if checksum.hexdigest() != digest:
                raise ValueError(f"checksum mismatch for {name}")
    return hashes


def _rust_args(
    directory: Path, hashes: dict[str, str], rust: dict, modules: list
) -> list[str]:
    manifest = json.loads((directory / _RUST_MANIFEST).read_bytes())
    if (
        type(manifest["schemaVersion"]) is not int
        or manifest["schemaVersion"] != 1
        or "artifact" in manifest
        or rust["manifest"] != f"control-plane/{_RUST_MANIFEST}"
        or rust["profile"] != "release"
        or any(
            manifest[key] != rust[key]
            for key in (
                "profile",
                "target",
                "sourceCommit",
                "lockfileSha256",
                "binarySha256",
            )
        )
        or manifest["requestedModules"] != sorted(modules)
        or manifest["effectiveModules"] != sorted(modules)
        or manifest["binarySha256"] != hashes[_RUST_BINARY]
        or hashes["rootfs/bin/nanofaas"] != hashes[_RUST_BINARY]
        or not os.access(directory / "rootfs/bin/nanofaas", os.X_OK)
    ):
        raise ValueError("Rust manifest or staged binary mismatch")
    if _RUST_ARGS not in hashes:
        if json.loads((directory / _IMAGE_ARGS).read_bytes()) != [
            "--listen",
            "0.0.0.0:8080",
            "--management-listen",
            "0.0.0.0:8081",
        ]:
            raise ValueError("unexpected Rust image defaults")
        return []
    args = json.loads((directory / _RUST_ARGS).read_bytes())
    if (
        hashes[_IMAGE_ARGS] != hashes[_RUST_ARGS]
        or not isinstance(args, list)
        or args == ["@/app/launch-args.json"]
        or any(not isinstance(arg, str) or re.search(r"[\0\r\n]", arg) for arg in args)
    ):
        raise ValueError("invalid Rust launch arguments")
    return args


def verified_command(output: Path, expected: str) -> tuple[Path, list[str]]:
    """Resolve absolute arguments since nsenter can change the working directory."""
    directory = output / "control-plane"
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError("unsafe server directory")
    report = output / "distribution.json"
    if report.is_symlink() or not report.is_file():
        raise ValueError("missing report")
    raw = report.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("report changed")
    data = json.loads(raw)
    servers = [c for c in data["components"] if c["kind"] == "control-plane"]
    if data["schemaVersion"] != 2 or len(servers) != 1:
        raise ValueError("expected one server in a v2 report")
    server = servers[0]
    mode = server["mode"]
    if (
        server["name"] != "control-plane"
        or server["artifact"] != "control-plane/"
        or server["image"]["status"] != "published"
        or (server["sdk"], mode)
        not in (("java", "jvm"), ("java", "native"), ("rust", "rust"))
    ):
        raise ValueError("expected a published control plane with a local artifact")
    hashes = _verify_files(directory, mode, server["files"])
    config = (directory / "config/recipe.yaml").as_uri()
    spring = f"-Dspring.config.additional-location=optional:{config}"
    if mode == "jvm":
        if (directory / "launch.args").read_text().splitlines() != [
            '"-jar"',
            '"app.jar"',
        ]:
            raise ValueError("unexpected Java entry point")
        return directory, [
            "java",
            "--enable-native-access=ALL-UNNAMED",
            "-Duser.home=" + os.environ["HOME"],
            f"@{directory / 'jvm.options'}",
            spring,
            "-jar",
            str(directory / "app.jar"),
        ]
    binary = directory / ("application" if mode == "native" else _RUST_BINARY)
    if not os.access(binary, os.X_OK):
        raise ValueError("server is not executable")
    args = (
        [spring]
        if mode == "native"
        else _rust_args(directory, hashes, server["rust"], data["modules"])
    )
    return directory, [str(binary), *args]


def main() -> None:
    """Enter the same rootless network and mount namespaces as the provider."""
    action, output, digest = sys.argv[1:]
    try:
        directory, command = verified_command(Path(output), digest)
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
    if command[0] == str(directory / _RUST_BINARY):
        # Rust rejects unknown NANOFAAS_* settings. Keep operator errors visible.
        for key in (
            "NANOFAAS_ROOT",
            "NANOFAAS_PLATFORM_ROOT",
            "NANOFAAS_CONTROL_PLANE_MODE",
            "NANOFAAS_CONTROL_PLANE_ARTIFACT",
            "NANOFAAS_CONTROL_PLANE_NATIVE_ARGS",
            "NANOFAAS_CONTAINERD_BINDHOST",
        ):
            os.environ.pop(key, None)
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
            *command,
        ],
    )


if __name__ == "__main__":
    main()
