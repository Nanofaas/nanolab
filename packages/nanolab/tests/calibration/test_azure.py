import hashlib
import json
import tarfile

import pytest

from nanolab.calibration.azure import require_pair
from nanolab.calibration.runner import command
from nanolab.config.environment import EnvironmentConfig


def environment(**azure):
    return EnvironmentConfig.model_validate(
        {
            "provider": "azure",
            "roles": {"stack": {"name": "cal-stack"}, "loadgen": {"name": "cal-load"}},
            "azure": {
                "resource_group": "test",
                "location": "westeurope",
                "priority": "Spot",
                "image_urn": "Canonical:ubuntu:server:fixed",
                "ssh_key_path": "/tmp/key.pub",
                **azure,
            },
        }
    )


def test_only_two_managed_spot_roles_are_accepted():
    require_pair(environment())
    with pytest.raises(ValueError, match="Spot"):
        require_pair(environment(priority="Regular"))
    with pytest.raises(ValueError, match="pinned"):
        require_pair(environment(image_urn="Canonical:ubuntu:server:latest"))
    config = environment()
    config.roles["loadgen"].name = config.roles["stack"].name
    with pytest.raises(ValueError, match="distinct"):
        require_pair(config)


def test_loadgen_image_can_differ_from_the_stack():
    from nanolab.application.vm_provider import vm_request_for_role

    config = environment(
        image_urn="Canonical:ubuntu:server-arm64:fixed",
        loadgen_image_urn="Canonical:ubuntu:server:fixed",
    )
    require_pair(config)
    assert (
        vm_request_for_role(config, "stack").azure_image_urn
        == "Canonical:ubuntu:server-arm64:fixed"
    )
    assert (
        vm_request_for_role(config, "loadgen").azure_image_urn
        == "Canonical:ubuntu:server:fixed"
    )
    with pytest.raises(ValueError, match="pinned"):
        require_pair(environment(loadgen_image_urn="Canonical:ubuntu:server:latest"))


def test_loadgen_refuses_unbounded_and_repeated_jobs(tmp_path):
    import asyncio

    from nanolab.calibration.loadgen import execute, validate_job

    job = {
        "id": "trial",
        "mode": "arrivals",
        "payload": {},
        "rate": 10,
        "duration": 20,
        "seed": 1,
    }
    validate_job(job)
    with pytest.raises(ValueError, match="nonfinite"):
        validate_job(job | {"rate": float("nan")})
    with pytest.raises(ValueError, match="identifier"):
        validate_job(job | {"id": "../escape"})
    (tmp_path / "trial.jsonl").touch()
    with pytest.raises(ValueError, match="overwrite"):
        asyncio.run(execute(job, "http://localhost:8080", tmp_path))


def git_head(root):
    return command("git", "-C", str(root), "rev-parse", "HEAD")


@pytest.fixture
def functions(tmp_path):
    root = tmp_path / "trusted functions"
    project = root / "functions/one-shot-workload/rust"
    (project / "src").mkdir(parents=True)
    (project / "src/main.rs").write_text("committed")
    for name in ("Dockerfile", ".dockerignore", "Cargo.toml", "Cargo.lock"):
        (project / name).touch()
    (root / "catalog.yaml").write_text(
        "schemaVersion: 1\nentries:\n"
        "  one-shot-workload: {path: functions/one-shot-workload}"
    )
    (project.parent / "function.yaml").write_text("name: one-shot-workload")
    (project / "deploy.yaml").write_text(
        "name: one-shot-workload-rust\n"
        "catalog: {family: one-shot-workload, runtime: rust}\n"
        "x-cli: {build: {context: '.', dockerfile: Dockerfile}}\n"
    )
    (root / "scripts").mkdir()
    (root / "scripts/prepare.py").write_text(
        """import os, sys
from pathlib import Path
assert sys.argv[1:] == ["one-shot-workload/rust"]
assert (Path(os.environ["NANOFAAS_SDK"]) / "sdk").is_file()
out = Path("functions/one-shot-workload/rust/.nanofaas")
(out / "crates").mkdir(parents=True)
(out / "config.toml").write_text("vendored")
"""
    )
    sdk = root / ".nanofaas/sdk"
    sdk.mkdir(parents=True)
    (sdk / "sdk").touch()
    for repo in (sdk, root):
        command("git", "init", "-q", str(repo))
        command("git", "-C", str(repo), "add", ".")
        command(
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-qm",
            "snapshot",
        )
    (project / "src/main.rs").write_text("dirty")
    (project / "src/secret").touch()
    (root / "scripts/prepare.py").write_text("raise AssertionError")
    return root


@pytest.mark.parametrize("failure", ["wrong-pin", "prepare"])
def test_bad_sdk_stops_before_azure(functions, tmp_path, monkeypatch, failure):
    import nanolab.calibration.azure as module
    from nanolab.calibration.rust import RustCalibrationConfig

    sdk = functions / ".nanofaas/sdk"
    (sdk / "sdk").unlink()
    if failure == "wrong-pin":
        command(
            "git",
            "-C",
            str(sdk),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-qam",
            "different SDK",
        )
    monkeypatch.setattr(module, "command", lambda *args: pytest.fail(str(args)))
    message = "pinned SDK" if failure == "wrong-pin" else "prepare failed"
    with pytest.raises((ValueError, RuntimeError), match=message):
        module.run_azure(
            RustCalibrationConfig(),
            environment(),
            tmp_path / "run",
            tmp_path,
            functions_root=functions,
        )
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_calibration_cli_only_uses_explicit_catalog(tmp_path, monkeypatch, explicit):
    import typer
    from typer.testing import CliRunner

    from nanolab.calibration import azure
    from nanolab.cli.calibration import install_calibration_commands

    app = typer.Typer()
    install_calibration_commands(app)
    config = tmp_path / "protocol.yaml"
    config.write_text("{}")
    env = tmp_path / "env.yaml"
    env.write_text(environment().model_dump_json(exclude_unset=True, by_alias=True))
    monkeypatch.setenv("NANOFAAS_FUNCTIONS_ROOT", "/unrelated")
    calls = []
    monkeypatch.setattr(
        azure, "run_azure", lambda *a, **kw: calls.append(kw.get("functions_root"))
    )
    args = [
        "calibrate",
        "azure",
        str(config),
        "--environment",
        str(env),
        "--run-dir",
        str(tmp_path / "run"),
        "--nanofaas-root",
        str(tmp_path),
    ]
    if explicit:
        args.extend(["--functions-root", str(tmp_path / "functions")])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert calls == [tmp_path / "functions" if explicit else None]


@pytest.mark.parametrize(
    "failure", ["second-vm", "retrieval", "standalone", "checksum", "upload"]
)
def test_workflow_compensates_partial_acquire_and_preserves_unretrieved_data(
    tmp_path, monkeypatch, failure, request
):
    from types import SimpleNamespace

    import nanolab.calibration.azure as module
    from nanolab.calibration.rust import RustCalibrationConfig

    root = tmp_path / "source"
    dockerfile = root / "functions/rust/one-shot-workload/Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    catalog = (
        request.getfixturevalue("functions")
        if failure in ("standalone", "checksum", "upload")
        else None
    )
    if catalog is None:
        dockerfile.touch()
    uploads = []
    builds = []
    checksum_calls = []
    removed = []
    retrieved = []
    ssh_updates = []

    def command(*args):
        if args[:3] == ("az", "vm", "list"):
            return "[]"
        if args[:5] == ("az", "network", "nsg", "rule", "update"):
            assert args[args.index("--name") + 1] == "SSH"
            assert args[args.index("--source-address-prefixes") + 1] == "192.0.2.3/32"
            ssh_updates.append(args[args.index("--nsg-name") + 1])
            return '["192.0.2.3/32"]'
        if "archive" in args:
            # The archive, unlike this working tree, has the nested project.
            with tarfile.open(args[args.index("-o") + 1], "w") as archive:
                archive.addfile(
                    tarfile.TarInfo("platform/control-plane/app/build.gradle")
                )
                archive.addfile(
                    tarfile.TarInfo("platform/control-plane/app/Dockerfile.from-source")
                )
            return ""
        return "revision"

    class Provider:
        def vm_exists(self, request) -> bool:
            return False

        def ensure_running(self, request):
            if request.name == "cal-load" and failure == "second-vm":
                raise RuntimeError("Spot capacity unavailable")
            return SimpleNamespace(return_code=0)

        def connection_host(self, request):
            return "192.0.2.1" if request.name == "cal-stack" else "192.0.2.2"

        def teardown(self, request):
            removed.append(request.name)
            return SimpleNamespace(return_code=0)

        def __init__(self):
            self.priorities = set()

        def restrict_inbound_sources(self, request, *, priority_base=1010, **kwargs):
            key = (request.name, priority_base)
            assert key not in self.priorities, "Azure NSG rule priority collision"
            self.priorities.add(key)

        def release_vm_facts(self, request):
            from sonata_tasks.vm.providers.azure import AzureVmFacts

            return AzureVmFacts("westeurope", "test", 30, "pinned")

        def exec_argv(self, request, argv):
            if "sha256sum" in argv:
                checksum_calls.append(request.name)
                assert request.name == "cal-stack"
                assert argv[-1].endswith("/rust-workload.tar")
                digest = hashlib.sha256(
                    (tmp_path / "run/rust-workload.tar").read_bytes()
                ).hexdigest()
                return SimpleNamespace(
                    return_code=0,
                    stdout="bad" if failure == "checksum" else digest + "  " + argv[-1],
                )
            if "build" in argv and "-f" in argv:
                builds.append(argv[-2:])
            if "nanolab-calibration-cp" in argv and "-f" in argv:
                assert argv[argv.index("-f") + 1] == (
                    "/opt/nanofaas/platform/control-plane/app/Dockerfile.from-source"
                )
            return SimpleNamespace(
                return_code=0,
                stderr="",
                stdout="ActiveState=inactive\nExecMainStatus=0",
            )

        def transfer_to(self, request, *, source, destination):
            if source.name == "rust-workload.tar":
                uploads.append(request.name)
                assert destination.endswith("/rust-workload.tar")
                if failure == "upload":
                    return SimpleNamespace(return_code=1, stderr="interrupted")
            return SimpleNamespace(return_code=0)

        def transfer_from(self, request, **kwargs):
            retrieved.append(request.name)
            return SimpleNamespace(return_code=1, stderr="Spot VM unreachable")

    monkeypatch.setattr(module, "command", command)
    monkeypatch.setattr(module, "provider_for_environment", lambda *args: Provider())
    monkeypatch.setattr(module, "resolve_operator_source", lambda *args: "192.0.2.3/32")
    with pytest.raises((RuntimeError, ExceptionGroup)):
        module.run_azure(
            RustCalibrationConfig(),
            environment(),
            tmp_path / "run",
            root,
            functions_root=catalog,
        )
    if catalog:
        assert uploads == ["cal-stack"]
        assert checksum_calls == ([] if failure == "upload" else ["cal-stack"])
        evidence = json.loads((tmp_path / "run/provenance.json").read_text())
        archive = tmp_path / "run/rust-workload.tar"
        assert evidence["functions_commit"] == git_head(catalog)
        assert evidence["workload_sdk_commit"] == git_head(catalog / ".nanofaas/sdk")
        assert (
            evidence["sha256"][archive.name]
            == hashlib.sha256(archive.read_bytes()).hexdigest()
        )
        with tarfile.open(archive) as tar:
            main = tar.extractfile("src/main.rs")
            config = tar.extractfile(".nanofaas/config.toml")
            assert main is not None and main.read() == b"committed"
            assert config is not None and config.read() == b"vendored"
            assert "src/secret" not in tar.getnames()
            assert ".git" not in tar.getnames()
    if failure in ("second-vm", "checksum", "upload"):
        assert not builds
        assert not retrieved
        assert set(removed) == {"cal-stack", "cal-load"}
    else:
        assert builds[0][-1] == "/opt/nanofaas"
        assert builds[1] == (
            ["/opt/nanofaas-workload/Dockerfile", "/opt/nanofaas-workload"]
            if catalog
            else [
                "/opt/nanofaas/functions/rust/one-shot-workload/Dockerfile",
                "/opt/nanofaas",
            ]
        )
        assert not removed
        assert set(retrieved) == {"cal-stack", "cal-load"}
        assert set(ssh_updates) == {"cal-stack-nsg", "cal-load-nsg"}
    assert not (tmp_path / "run/.loadgen-token").exists()
    if failure == "retrieval":
        assert (tmp_path / "run/retrieval-failure.json").exists()
