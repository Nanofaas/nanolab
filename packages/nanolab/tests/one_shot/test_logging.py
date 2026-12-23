"""Optional collector lifecycle must preserve legacy runs and external resources."""

from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from nanolab.config.one_shot import OneShotConfig
from nanolab.one_shot.infrastructure import NodeResource
from nanolab.tasks.resource_tasks import acquire_now, release_now, resource_of


def make_backend_assets(root: Path, monkeypatch) -> Path:
    monkeypatch.delenv("NANOFAAS_PLATFORM_ROOT", raising=False)
    assets = root / "deploy/observability"
    assets.mkdir(parents=True)
    (assets / "compose.yaml").write_text("services: {loki: {image: grafana/loki}}\n")
    (assets / "loki.yaml").write_text("auth_enabled: false\n")
    (assets / "grafana-datasources.yaml").write_text("apiVersion: 1\ndatasources: []\n")
    return assets


def settings(logs=None):
    data = {
        "provider": "multipass",
        "purpose": "workflow-validation",
        "nodes": [
            {"id": "edge-0", "kind": "edge"},
            {"id": "edge-1", "kind": "edge"},
            {"id": "cloud", "kind": "cloud"},
        ],
        "functions": {"f": {"input": {}, "cpu": 0.5, "maxReplicas": 2}},
    }
    if logs is not None:
        # A run resolves the category from its checkout; these use the newer one.
        data["observability"] = {"logs": {"queueLogger": "scheduler", **logs}}
    return OneShotConfig.model_validate(data)


def test_disabled_preserves_legacy_budget_and_fingerprint():
    assert not settings().observability.logs.enabled


def test_enabled_reserves_collector_and_rejects_missing_endpoint():
    with pytest.raises(ValidationError, match="endpoint"):
        settings({"enabled": True})
    config = settings(
        {"enabled": True, "endpoint": "http://192.168.64.1:3100/loki/api/v1/push"}
    )
    assert config.observability.logs.cpu == 0.1
    assert config.observability.logs.memory_mib == 64
    assert config.observability.logs.buffer_mib == 256
    fingerprint = config.observability.logs.fingerprint()
    assert fingerprint is not None and fingerprint["format"] == "json"


def test_logging_fingerprint_excludes_run_identity_and_includes_budget():
    first = settings(
        {
            "enabled": True,
            "endpoint": "http://192.168.64.1:3100/loki/api/v1/push",
            "campaignId": "first",
        }
    )
    second = settings(
        {
            "enabled": True,
            "endpoint": "http://192.168.64.1:3100/loki/api/v1/push",
            "campaignId": "second",
        }
    )
    assert (
        first.observability.logs.fingerprint()
        == second.observability.logs.fingerprint()
    )
    second.observability.logs.cpu = 0.2
    assert (
        first.observability.logs.fingerprint()
        != second.observability.logs.fingerprint()
    )


def test_collector_memory_must_leave_room_for_function_pool():
    data = settings(
        {
            "enabled": True,
            "endpoint": "http://192.168.64.1:3100/loki/api/v1/push",
            "memoryMiB": 1024,
        }
    ).model_dump(by_alias=True)
    for node in data["nodes"]:
        node["memoryMiB"] = 1024
    with pytest.raises(ValidationError, match="collector"):
        OneShotConfig.model_validate(data)


def test_external_backend_is_never_mutated(tmp_path, monkeypatch):
    from sonata_engine import TaskInputs

    from nanolab.tasks.one_shot.logging import backend_resource

    monkeypatch.setattr(
        "nanolab.tasks.one_shot.logging.subprocess.run",
        lambda *args, **kwargs: pytest.fail("external backend mutation"),
    )
    logs = settings(
        {"enabled": True, "endpoint": "http://10.0.0.1:3100/loki/api/v1/push"}
    ).observability.logs
    resource = backend_resource(logs, root=tmp_path, run_dir=tmp_path)
    inputs = TaskInputs._for_resources({}, set())
    endpoint = acquire_now(resource, inputs)
    release_now(resource, inputs, endpoint)
    assert endpoint == logs.endpoint


def fake_collector(
    tmp_path,
    monkeypatch,
    *,
    running=True,
    export_error=False,
    metrics="",
    archive_error=False,
    queue_logger=None,
):
    import hashlib
    import json
    from types import SimpleNamespace

    from sonata_engine import TaskInputs

    from nanolab.tasks.one_shot.logging import collector_resource

    root = tmp_path / "root"
    platform = tmp_path / "platform"
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(platform))
    assets = platform / "deploy/observability"
    assets.mkdir(parents=True)
    for filename in ["fluent-bit.conf", "parsers.conf"]:
        (assets / filename).write_text(filename)
    commands = []

    class Node:
        provider: "Node"

        def __init__(self):
            self.recovery: list[str] = []

        config = SimpleNamespace(id="edge-0", kind="edge")
        request = object()
        vm = resource_of(
            "vm", lambda _: SimpleNamespace(home="/home/ubuntu"), lambda *_: None
        )

        def command(self, argv):
            commands.append(argv)
            if export_error and argv[0] == "python3":
                raise RuntimeError("metrics down")
            text = ""
            if argv[:2] == ("mktemp", "-d"):
                text = "/home/ubuntu/private"
            if argv[0] == "python3":
                text = metrics
            if argv[:3] == ("docker", "volume", "inspect"):
                text = "/var/lib/docker/volumes/owned/_data"
            if argv[:2] == ("sha256sum", "/home/ubuntu"):
                raise AssertionError("unexpected path")
            if argv[0] == "sha256sum":
                text = (
                    hashlib.sha256(b"recoverable-state").hexdigest() + "  " + argv[1]
                    if argv[1].endswith("state.tar.gz")
                    else "\n".join(
                        hashlib.sha256(
                            (assets / Path(value).name).read_bytes()
                        ).hexdigest()
                        + "  "
                        + value
                        for value in argv[1:]
                    )
                )
            if argv[:2] == ("docker", "info"):
                text = "json-file" if "LoggingDriver" in argv[-1] else "/var/lib/docker"
            if argv[:2] == ("docker", "inspect"):
                text = json.dumps(
                    [
                        {
                            "HostConfig": {
                                "NanoCpus": 100000000,
                                "Memory": 64 * 1024 * 1024,
                            },
                            "Image": "sha256:known",
                            "State": {"Running": running},
                        }
                    ]
                )
            return SimpleNamespace(stdout=text, stderr="", return_code=0)

        def exec_argv(self, request, argv):
            commands.append(argv)
            if argv[:3] == ("docker", "volume", "inspect"):
                return SimpleNamespace(return_code=1, stdout="", stderr="not found")
            return SimpleNamespace(return_code=0, stdout="", stderr="")

        def transfer_to(self, *args, **kwargs):
            return SimpleNamespace(return_code=0)

        def transfer_from(self, *args, **kwargs):
            commands.append(("archive-transfer",))
            if archive_error:
                raise OSError("archive disk full")
            kwargs["destination"].write_bytes(b"recoverable-state")
            return SimpleNamespace(return_code=0)

    from pathlib import Path

    node = Node()
    node.provider = node
    bootstrap = resource_of("boot", lambda _: None, lambda *_: None)
    backend = resource_of(
        "external", lambda _: "http://10.0.0.1:3100/loki/api/v1/push", lambda *_: None
    )
    logs = settings(
        {
            "enabled": True,
            "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
            **({"queueLogger": queue_logger} if queue_logger else {}),
        }
    ).observability.logs
    resource = collector_resource(
        cast(NodeResource, node),
        logs,
        bootstrap=bootstrap,
        backend=backend,
        root=root,
        run_dir=tmp_path / "run",
        mode="BASELINE",
    )
    monkeypatch.setattr("nanolab.tasks.one_shot.logging.time.sleep", lambda _: None)

    inputs = TaskInputs._for_resources(
        {
            node.vm: SimpleNamespace(home="/home/ubuntu"),
            backend: logs.endpoint,
            bootstrap: None,
        },
        {node.vm, backend, bootstrap},
    )
    return resource, inputs, commands


def successful_query(monkeypatch):
    import httpx

    monkeypatch.setattr(
        "nanolab.tasks.one_shot.logging.httpx.Client.get",
        lambda *args, **kwargs: httpx.Response(
            200,
            request=httpx.Request("GET", "http://loki.test"),
            json={
                "data": {
                    "result": []
                    if "QueueObservation" in kwargs.get("params", {}).get("query", "")
                    else [{"values": [["1", "record"]]}]
                }
            },
        ),
    )


@pytest.mark.parametrize(
    "metrics",
    [
        "",
        'fluentbit_input_records_total{name="tail.0"} 3\n'
        'fluentbit_output_proc_records_total{name="loki.0"} 1\n'
        'fluentbit_output_dropped_records_total{name="loki.0"} 1\n',
        'fluentbit_input_records_total{name="tail.0"} 3\n'
        'fluentbit_output_proc_records_total{name="loki.0"} 1\n'
        'fluentbit_output_dropped_records_total{name="loki.0"} 0\n',
    ],
)
def test_successful_query_is_not_proof_of_complete_collection(
    tmp_path, monkeypatch, metrics
):
    import json

    resource, inputs, commands = fake_collector(tmp_path, monkeypatch, metrics=metrics)
    successful_query(monkeypatch)
    value = acquire_now(resource, inputs)
    release_now(resource, inputs, value)
    directory = tmp_path / "run/logging/edge-0"
    status = json.loads((directory / "status.json").read_text())
    assert status["status"] == "partial"
    assert status["exportStatus"] == "complete"
    assert (directory / "collector-state.tar.gz").read_bytes() == b"recoverable-state"
    archive_at = commands.index(("archive-transfer",))
    assert archive_at < next(
        i for i, argv in enumerate(commands) if argv[:3] == ("docker", "volume", "rm")
    )


def test_existing_metrics_endpoint_cannot_hide_a_dead_owned_agent(
    tmp_path, monkeypatch
):
    resource, inputs, _ = fake_collector(tmp_path, monkeypatch, running=False)
    with pytest.raises(RuntimeError, match=r"collector.*running"):
        acquire_now(resource, inputs)


def test_export_failure_is_partial_and_owned_cleanup_still_runs(tmp_path, monkeypatch):
    import json

    import httpx

    resource, inputs, commands = fake_collector(
        tmp_path, monkeypatch, export_error=True
    )

    def fail(*args, **kwargs):
        raise httpx.ConnectError("backend down")

    monkeypatch.setattr("nanolab.tasks.one_shot.logging.httpx.Client.get", fail)
    value = acquire_now(resource, inputs)
    release_now(resource, inputs, value)
    status = json.loads((tmp_path / "run/logging/edge-0/status.json").read_text())
    assert status["status"] == "partial"
    assert (tmp_path / "run/logging/edge-0/collector-state.tar.gz").exists()
    assert any(argv[:3] == ("docker", "rm", "-f") for argv in commands)
    assert any(argv[:3] == ("docker", "volume", "rm") for argv in commands)
    assert not any(argv[:2] == ("docker", "compose") for argv in commands)


def test_drained_collection_requires_delivery_counters_and_verified_archive(
    tmp_path, monkeypatch
):
    import json

    metrics = (
        'fluentbit_input_records_total{name="tail.0"} 1\n'
        'fluentbit_output_proc_records_total{name="loki.0"} 1\n'
        'fluentbit_output_dropped_records_total{name="loki.0"} 0\n'
    )
    resource, inputs, commands = fake_collector(tmp_path, monkeypatch, metrics=metrics)
    successful_query(monkeypatch)
    value = acquire_now(resource, inputs)
    release_now(resource, inputs, value)
    status = json.loads((tmp_path / "run/logging/edge-0/status.json").read_text())
    assert status["status"] == "complete"
    assert status["collection"]["status"] == "drained"
    assert status["stateArchive"] == "verified"
    stop = next(i for i, argv in enumerate(commands) if argv[:2] == ("docker", "stop"))
    assert stop < commands.index(("archive-transfer",))


def test_measured_collector_config_is_in_profile_fingerprint(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from nanolab.tasks.one_shot.calibration import environment_identity

    config = settings(
        {"enabled": True, "endpoint": "http://10.0.0.1:3100/loki/api/v1/push"}
    )
    from datetime import UTC, datetime

    from nanolab.tasks.one_shot.preflight import TopologyEvidence

    topology = TopologyEvidence(
        measured_at=datetime.now(UTC),
        generator_location="operator-host",
        nodes=[],
        logging={
            node.id: {
                "image": "sha256:known",
                "configSha256": {"fluent-bit.conf": "a" * 64},
            }
            for node in config.nodes
        },
    )
    built = SimpleNamespace(
        source={"revision": "a" * 40}, recipe_sha256="b" * 64, components=[]
    )
    read_bytes = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda path: (
            b"processor: 0\n" if path == Path("/proc/cpuinfo") else read_bytes(path)
        ),
    )
    first = environment_identity(config, topology, built)[0]
    config.observability.logs.queue_logger = "execution"
    assert environment_identity(config, topology, built)[0] != first
    config.observability.logs.queue_logger = "scheduler"
    config.observability.logs.campaign_id = "new-run"
    assert environment_identity(config, topology, built)[0] == first
    assert topology.logging is not None
    topology.logging["edge-0"]["configSha256"]["fluent-bit.conf"] = "c" * 64
    assert environment_identity(config, topology, built)[0] != first
    topology.logging = None
    with pytest.raises(ValueError, match="collector identities"):
        environment_identity(config, topology, built)


@pytest.mark.parametrize("capacity", [(7, 100000), (20, 12500)])
def test_owned_backend_is_reserved_in_host_budget(monkeypatch, capacity):
    from nanolab.config import EnvironmentConfig
    from nanolab.one_shot.infrastructure import build_one_shot_resources

    config = settings(
        {
            "enabled": True,
            "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
            "backendOwned": True,
            "backendBind": "10.0.0.1",
        }
    )
    environment = EnvironmentConfig.model_validate(
        {"provider": "multipass", "roles": {"stack": {"name": "logging"}}}
    )
    monkeypatch.setattr(
        "nanolab.one_shot.infrastructure.host_capacity", lambda: capacity
    )
    with pytest.raises(ValueError, match="backend"):
        build_one_shot_resources(config, environment)


def test_export_disk_error_does_not_skip_owned_cleanup(tmp_path, monkeypatch):
    from pathlib import Path

    resource, inputs, commands = fake_collector(
        tmp_path, monkeypatch, archive_error=True
    )
    value = acquire_now(resource, inputs)

    def disk_full(*args, **kwargs):
        raise OSError("export disk full")

    monkeypatch.setattr(Path, "write_text", disk_full)
    with pytest.raises(RuntimeError, match="state archive"):
        release_now(resource, inputs, value)
    assert any(argv[:3] == ("docker", "rm", "-f") for argv in commands)
    assert not any(argv[:3] == ("docker", "volume", "rm") for argv in commands)


def test_compensation_does_not_repeat_completed_cleanup_after_archive_failure(
    tmp_path, monkeypatch
):
    resource, inputs, commands = fake_collector(
        tmp_path, monkeypatch, archive_error=True
    )
    successful_query(monkeypatch)
    value = acquire_now(resource, inputs)
    with pytest.raises(RuntimeError, match="state archive"):
        release_now(resource, inputs, value)
    count = len(commands)
    release_now(resource, inputs, value)
    assert len(commands) == count


def test_backend_export_disk_error_does_not_skip_owned_cleanup(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from sonata_engine import TaskInputs

    from nanolab.tasks.one_shot.logging import backend_resource

    logs = settings(
        {
            "enabled": True,
            "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
            "backendOwned": True,
            "backendBind": "10.0.0.1",
        }
    ).observability.logs
    commands = []

    def run(argv, **kwargs):
        commands.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def disk_full(*args, **kwargs):
        raise OSError("export disk full")

    monkeypatch.setattr("nanolab.tasks.one_shot.logging.subprocess.run", run)
    monkeypatch.setattr(
        "nanolab.tasks.one_shot.logging.subprocess.check_output",
        lambda *args, **kwargs: "",
    )
    assets = make_backend_assets(tmp_path / "platform", monkeypatch)
    monkeypatch.setenv("NANOFAAS_PLATFORM_ROOT", str(tmp_path / "platform"))
    monkeypatch.setattr(Path, "write_text", disk_full)
    resource = backend_resource(logs, root=tmp_path, run_dir=tmp_path)
    assert logs.endpoint is not None
    assert logs.endpoint is not None
    with pytest.raises(RuntimeError, match="archive"):
        release_now(resource, TaskInputs._for_resources({}, set()), logs.endpoint)
    assert any("down" in argv for argv in commands)
    assert str(assets / "compose.yaml") in commands[-1]


def test_backend_rejects_unconfigured_endpoint_even_outside_scenario(tmp_path):
    from nanolab.tasks.one_shot.logging import backend_resource

    with pytest.raises(ValueError, match="endpoint"):
        backend_resource(settings().observability.logs, root=tmp_path, run_dir=tmp_path)


@pytest.mark.parametrize(
    "image",
    ["registry.example:5000/fluent-bit", "registry.example:5000/fluent-bit:latest"],
)
def test_registry_port_does_not_pin_an_image(image):
    with pytest.raises(ValidationError, match="pinned"):
        settings(
            {
                "enabled": True,
                "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
                "image": image,
            }
        )


@pytest.mark.parametrize("bind", ["0.0.0.0", "8.8.8.8"])
def test_owned_backend_requires_private_vm_facing_binding(bind):
    with pytest.raises(ValidationError, match="private"):
        settings(
            {
                "enabled": True,
                "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
                "backendOwned": True,
                "backendBind": bind,
            }
        )


def test_backend_raw_is_stopped_and_archived_before_volume_removal(
    tmp_path, monkeypatch
):
    from pathlib import Path
    from types import SimpleNamespace

    from sonata_engine import TaskInputs

    from nanolab.tasks.one_shot.logging import backend_resource

    logs = settings(
        {
            "enabled": True,
            "endpoint": "http://10.0.0.1:3100/loki/api/v1/push",
            "backendOwned": True,
            "backendBind": "10.0.0.1",
        }
    ).observability.logs
    calls = []
    make_backend_assets(tmp_path, monkeypatch)

    def command(argv, **kwargs):
        calls.append(argv)
        if argv[:2] == ["docker", "cp"]:
            target = Path(argv[-1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "chunk").write_bytes(b"preserved Loki data")
        return SimpleNamespace(
            returncode=0, stdout="owned-loki\n" if "ps" in argv else "", stderr=""
        )

    monkeypatch.setattr("nanolab.tasks.one_shot.logging.subprocess.run", command)
    monkeypatch.setattr(
        "nanolab.tasks.one_shot.logging.subprocess.check_output", lambda *a, **kw: ""
    )
    resource = backend_resource(logs, root=tmp_path, run_dir=tmp_path)
    assert logs.endpoint is not None
    release_now(resource, TaskInputs._for_resources({}, set()), logs.endpoint)
    assert (
        tmp_path / "logging/backend-data/chunk"
    ).read_bytes() == b"preserved Loki data"
    assert (tmp_path / "logging/backend-data-sha256.json").exists()
    stop = next(i for i, c in enumerate(calls) if "stop" in c)
    copy = next(i for i, c in enumerate(calls) if c[:2] == ["docker", "cp"])
    down = next(i for i, c in enumerate(calls) if "down" in c)
    assert stop < copy < down


def test_collector_export_disk_failure_is_operational_after_cleanup(
    tmp_path, monkeypatch
):
    from pathlib import Path

    resource, inputs, commands = fake_collector(tmp_path, monkeypatch)
    successful_query(monkeypatch)
    value = acquire_now(resource, inputs)
    original = Path.write_text

    def disk_full(path, *args, **kwargs):
        if path.name == "collector-metrics.txt":
            raise OSError("export disk full")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", disk_full)
    with pytest.raises(RuntimeError, match="export"):
        release_now(resource, inputs, value)
    assert any(argv[:3] == ("docker", "rm", "-f") for argv in commands)
    assert any(argv[:3] == ("docker", "volume", "rm") for argv in commands)


def test_malformed_successful_log_query_keeps_partial_status_and_archives_state(
    tmp_path, monkeypatch
):
    import json

    import httpx

    resource, inputs, _commands = fake_collector(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "nanolab.tasks.one_shot.logging.httpx.Client.get",
        lambda *args, **kwargs: httpx.Response(
            200,
            request=httpx.Request("GET", "http://loki.test"),
            json={"data": {"result": [{}]}},
        ),
    )
    value = acquire_now(resource, inputs)
    release_now(resource, inputs, value)
    directory = tmp_path / "run/logging/edge-0"
    status = json.loads((directory / "status.json").read_text())
    assert status["exportStatus"] == status["status"] == "partial"
    assert any("values" in issue for issue in status["issues"])
    assert (directory / "collector-state.tar.gz").read_bytes() == b"recoverable-state"
    assert "status.json" in json.loads((directory / "sha256.json").read_text())


@pytest.mark.parametrize("category", ["scheduler", "execution"])
@pytest.mark.parametrize("has_events", [False, True])
def test_queue_export_uses_selected_logger_and_marks_empty_active_queue(
    tmp_path,
    monkeypatch,
    category,
    has_events,
):
    import json

    import httpx

    resource, inputs, _commands = fake_collector(
        tmp_path,
        monkeypatch,
        queue_logger=category if category == "execution" else None,
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    (run_dir / "queue-samples-edge-0.jsonl").write_text(
        json.dumps({"samples": [{"name": "sync_queue_admitted_total", "value": 1}]})
        + "\n"
    )
    queries = []

    def query(_http, url, *, params, **kwargs):
        queries.append(params["query"])
        values = []
        if has_events and " | logger=" in queries[-1]:
            for received, stage, monotonic in (
                (1, "DISPATCH", 20),
                (2, "QUEUED", 10),
            ):
                values.append(
                    [
                        str(received),
                        json.dumps(
                            {
                                "attributes": {
                                    "processId": "p",
                                    "executionId": "job",
                                    "attempt": 1,
                                    "function": "f",
                                    "event": stage,
                                    "monotonicNanos": monotonic,
                                },
                            }
                        ),
                    ]
                )
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"data": {"result": [{"values": values}]}},
        )

    monkeypatch.setattr("nanolab.tasks.one_shot.logging.httpx.Client.get", query)
    release_now(resource, inputs, acquire_now(resource, inputs))
    directory = run_dir / "logging/edge-0"
    assert 'node="edge-0"' in queries[-1]
    assert (
        f'logger="it.unimib.datai.nanofaas.{category}.QueueObservation"' in queries[-1]
    )
    status = json.loads((directory / "status.json").read_text())
    assert status["exportStatus"] == "complete"
    queue = status["queueEventExport"]
    assert queue["events"] == (2 if has_events else 0)
    assert queue["measurementComplete"] is has_events
    assert queue["status"] == ("complete" if has_events else "partial")
    if has_events:
        timing = json.loads((directory / "queue-timings.jsonl").read_text())
        assert timing["queueWaitSeconds"] == 10 / 1e9


_QUEUE_CLASS = "src/main/java/it/unimib/datai/nanofaas/{}/QueueObservation.java"


def _checkout(root, module, package):
    source = root / "platform" / "libs" / module / _QUEUE_CLASS.format(package)
    source.parent.mkdir(parents=True)
    source.write_text("final class QueueObservation {}\n")
    return root


@pytest.mark.parametrize(
    ("module", "package"),
    [("execution-runtime", "execution"), ("scheduler", "scheduler")],
)
def test_the_queue_category_comes_from_the_checkout_being_run(
    tmp_path, monkeypatch, module, package
):
    """Name the queue category the checkout being run uses.

    Reproduced: the default named `scheduler`, which the CI-pinned revision
    and the November experiments' revisions do not have, so their queue
    logger stayed OFF.
    """
    from types import SimpleNamespace

    from nanolab.application.inputs import load_scenario
    from nanolab.plans import dispatch

    seen = []
    monkeypatch.setattr(
        "nanolab.plans.one_shot_calibration.build_one_shot_calibration_plan",
        lambda scenario, *_a, **_k: seen.append(scenario) or "plan",
    )
    scenario = load_scenario(Path("one-shot-multifunction-calibration.yaml"))
    assert scenario.one_shot is not None
    assert scenario.one_shot.observability.logs.enabled
    checkout = _checkout(tmp_path / "nanofaas", module, package)
    paths = SimpleNamespace(nanofaas_root=checkout, runs_dir=tmp_path / "runs")

    dispatch.build_scenario_workflow(scenario, object(), paths=paths)  # type: ignore[arg-type]

    (resolved,) = seen
    logs = resolved.one_shot.observability.logs
    assert logs.logger_name() == f"it.unimib.datai.nanofaas.{package}.QueueObservation"
    assert logs.fingerprint()["queueLoggerName"] == logs.logger_name()


def test_an_explicit_queue_category_overrides_the_checkout(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from nanolab.application.inputs import load_scenario
    from nanolab.plans import dispatch

    seen = []
    monkeypatch.setattr(
        "nanolab.plans.one_shot_calibration.build_one_shot_calibration_plan",
        lambda scenario, *_a, **_k: seen.append(scenario) or "plan",
    )
    scenario = load_scenario(Path("one-shot-multifunction-calibration.yaml"))
    assert scenario.one_shot is not None
    scenario.one_shot.observability.logs.queue_logger = "scheduler"
    checkout = _checkout(tmp_path / "nanofaas", "execution-runtime", "execution")
    paths = SimpleNamespace(nanofaas_root=checkout, runs_dir=tmp_path / "runs")

    dispatch.build_scenario_workflow(scenario, object(), paths=paths)  # type: ignore[arg-type]

    assert seen[0].one_shot.observability.logs.queue_logger == "scheduler"


def test_a_checkout_without_queue_observation_is_refused(tmp_path):
    from nanolab.config.one_shot import queue_category

    with pytest.raises(ValueError, match="no QueueObservation"):
        queue_category(tmp_path)
