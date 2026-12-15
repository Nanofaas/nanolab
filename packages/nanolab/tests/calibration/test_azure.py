import pytest

from nanolab.calibration.azure import require_pair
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


@pytest.mark.parametrize("failure", ["second-vm", "retrieval"])
def test_workflow_compensates_partial_acquire_and_preserves_unretrieved_data(
    tmp_path, monkeypatch, failure
):
    from types import SimpleNamespace

    import nanolab.calibration.azure as module
    from nanolab.calibration.rust import RustCalibrationConfig

    root = tmp_path / "source"
    dockerfile = root / "functions/rust/one-shot-workload/Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    dockerfile.touch()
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
            import tarfile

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
            if "nanolab-calibration-cp" in argv and "-f" in argv:
                assert argv[argv.index("-f") + 1] == (
                    "/opt/nanofaas/platform/control-plane/app/Dockerfile.from-source"
                )
            return SimpleNamespace(
                return_code=0,
                stderr="",
                stdout="ActiveState=inactive\nExecMainStatus=0",
            )

        def transfer_to(self, *args, **kwargs):
            return SimpleNamespace(return_code=0)

        def transfer_from(self, request, **kwargs):
            retrieved.append(request.name)
            return SimpleNamespace(return_code=1, stderr="Spot VM unreachable")

    monkeypatch.setattr(module, "command", command)
    monkeypatch.setattr(module, "provider_for_environment", lambda *args: Provider())
    monkeypatch.setattr(module, "resolve_operator_source", lambda *args: "192.0.2.3/32")
    with pytest.raises((RuntimeError, ExceptionGroup)):
        module.run_azure(RustCalibrationConfig(), environment(), tmp_path / "run", root)
    if failure == "second-vm":
        assert set(removed) == {"cal-stack", "cal-load"}
    else:
        assert not removed
        assert set(retrieved) == {"cal-stack", "cal-load"}
        assert set(ssh_updates) == {"cal-stack-nsg", "cal-load-nsg"}
    assert not (tmp_path / "run/.loadgen-token").exists()
    if failure == "retrieval":
        assert (tmp_path / "run/retrieval-failure.json").exists()
