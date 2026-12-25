"""Owned open-loop capacity trials reuse the campaign generator and SDK collector."""

from __future__ import annotations

import math
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from nanolab.config.one_shot import resolve_node_functions
from nanolab.one_shot.vm_resources import capacity_telemetry_enabled
from nanolab.tasks.one_shot.artifacts import (
    append_observation,
    canonical_bytes,
    write_immutable_artifact,
)
from nanolab.tasks.one_shot.trace import TraceArtifact, request_schedule
from nanolab.tasks.resource_tasks import acquire_now, release_now


def _capacity_vectors(topology, settings, functions, replicas, rates, window_seconds):
    """Validate per-node memory and arrival grids before acquiring runtimes."""
    aliases = getattr(topology, "function_aliases", {})
    node_settings, counts, effective = {}, {}, {}
    for node, vector in replicas.items():
        node_config = next(
            (entry for entry in settings.nodes if entry.id == node), None
        )
        if node_config is None or node not in topology.endpoints:
            raise ValueError("unknown capacity node")
        local = {
            aliases.get(name, name): fn
            for name, fn in resolve_node_functions(settings, node).items()
        }
        node_settings[node] = local
        if (
            not isinstance(vector, dict)
            or not isinstance(rates[node], dict)
            or set(vector) - set(functions)
            or set(rates[node]) - set(functions)
        ):
            raise ValueError("capacity function scope mismatch")
        counts[node], effective[node] = {}, {}
        for function in functions:
            count = vector.get(function, 0)
            rate = rates[node].get(function, 0)
            if (
                type(count) is not int
                or count < 0
                or count > local[function].max_replicas
                or isinstance(rate, bool)
                or not isinstance(rate, (int, float))
                or not math.isfinite(rate)
                or rate < 0
            ):
                raise ValueError("invalid capacity replicas/rate")
            if (count == 0 and rate != 0) or (count > 0 and rate == 0):
                raise ValueError("capacity active replica/rate scope mismatch")
            rounded = round(rate * window_seconds) / window_seconds
            if rate > 0 and rounded <= 0:
                raise ValueError("capacity arrival grid loses positive load")
            counts[node][function], effective[node][function] = count, rounded
        if not any(counts[node].values()):
            raise ValueError("capacity node has no active function")
        if (
            sum(counts[node][name] * local[name].memory_mib for name in functions)
            > node_config.memory_capacity_mib
        ):
            raise ValueError("capacity replica vector exceeds memory pool")
    return node_settings, counts, effective


@dataclass(frozen=True)
class _Trial:
    """One capacity trial's validated inputs; `scalar` marks the one-function form."""

    topology: Any
    settings: Any
    inputs: Any
    value: Any
    rates: dict[str, dict[str, float]]
    node_settings: dict[str, dict[str, Any]]
    counts: dict[str, dict[str, int]]
    effective: dict[str, dict[str, float]]
    scalar: bool
    repetition: int
    run_dir: Path
    warmup_seconds: int
    measurement_seconds: int

    @property
    def functions(self) -> list[str]:
        return list(self.topology.function_settings)

    @property
    def window_seconds(self) -> int:
        return self.warmup_seconds + self.measurement_seconds

    def require_memory(self, node_id: str, name: str, replica: int, when: str):
        """Return a check that one replica still runs under its declared limits."""
        from nanolab.tasks.one_shot.preflight import (
            collect_container_cgroup,
            validate_strict_cgroup,
        )

        expected = self.node_settings[node_id][name]

        def check(observed) -> None:
            sample = collect_container_cgroup(
                self.topology.resources.nodes[node_id], observed
            )
            write_immutable_artifact(
                self.run_dir / f"{node_id}-{name}-r{replica}-cgroup-{when}.json",
                canonical_bytes(sample),
            )
            validate_strict_cgroup(
                sample, memory_mib=expected.memory_mib, cpu=expected.cpu
            )

        return check


def _set_replicas(http, gateway: str, name: str, count: int) -> None:
    http.put(
        gateway + f"/v1/functions/{name}/replicas",
        json={"replicas": count},
        timeout=30,
    ).raise_for_status()


def _drain_previous(http, gateway: str, node, functions: list[str]) -> None:
    """Drain the previous configuration before growing a new feasible one."""
    for name in functions:
        _set_replicas(http, gateway, name, 0)
        deadline = time.monotonic() + 30
        while node.command(
            (
                "docker",
                "ps",
                "-q",
                "--filter",
                "label=io.nanofaas.managed=true",
                "--filter",
                f"label=io.nanofaas.function={node.request.name}/{name}",
            )
        ).stdout.strip():
            if time.monotonic() >= deadline:
                raise RuntimeError("capacity previous replicas did not drain")
            time.sleep(0.1)


def _await_replica(http, node, name: str, inputs, replica: int):
    """Wait for one replica that proves it runs a single physical handler."""
    from nanolab.tasks.one_shot.preflight import runtime_endpoint

    deadline = time.monotonic() + 30
    while True:
        try:
            runtime, observed = runtime_endpoint(
                node, name, inputs=inputs, replica=replica
            )
            status = http.get(runtime + "/runtime/status", timeout=2)
            status.raise_for_status()
            if (
                status.json().get("maxConcurrentHandlers") != 1
                or status.json().get("physicalReleaseProof") is not True
            ):
                raise ValueError("capacity replica lacks physical c1 proof")
            return runtime, observed
        except (httpx.HTTPError, RuntimeError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def _warm_replica(trial: _Trial, http, node_id: str, name: str, replica: int) -> str:
    """Bring one replica to a measured-ready state and return its URL."""
    # Imports are local because the public experiment module uses calibration's
    # checksum oracle; this task reuses its existing lifecycle rather than a CLI.
    from nanolab.tasks.one_shot.calibration import measure_invocation

    runtime, observed = _await_replica(
        http, trial.topology.resources.nodes[node_id], name, trial.inputs, replica
    )
    if trial.settings.strict_memory:
        if (
            observed.get("HostConfig", {}).get("MemorySwap")
            != trial.node_settings[node_id][name].memory_mib * 1024 * 1024
        ):
            raise ValueError("capacity strict swap limit mismatch")
        trial.require_memory(node_id, name, replica, "before")(observed)
    timeout = trial.settings.calibration.timeout_seconds
    warm = measure_invocation(
        http,
        runtime,
        payload=trial.topology.function_settings[name].input,
        execution_id=f"capacity-warm-{node_id}-{name}-{replica}-{trial.run_dir.name}",
        expected_output=trial.value["outputs"][name],
        timeout_seconds=timeout,
        release_timeout_seconds=timeout,
    )
    if warm["state"] != "complete":
        raise ValueError("capacity replica warmup failed")
    return runtime


def _start_replicas(trial: _Trial) -> dict[str, dict[str, list[str]]]:
    """Scale every node to its vector and return the warm runtimes by function."""
    urls: dict[str, dict[str, list[str]]] = {}
    with httpx.Client(trust_env=False) as http:
        for node_id, vector in trial.counts.items():
            gateway = trial.inputs.resource(trial.topology.endpoints[node_id])
            if not trial.scalar:
                _drain_previous(
                    http,
                    gateway,
                    trial.topology.resources.nodes[node_id],
                    trial.functions,
                )
            urls[node_id] = {}
            for name, count in vector.items():
                if not count:
                    continue
                _set_replicas(http, gateway, name, count)
                urls[node_id][name] = [
                    _warm_replica(trial, http, node_id, name, replica)
                    for replica in range(1, count + 1)
                ]
    return urls


def _logical_schedule(trial: _Trial, monitor, lead, captured_at, captured_mono):
    """Tie the trial to the workflow's clock probes, which must enclose it."""
    probe_directory, run_dir = monitor.probe_directory, trial.run_dir.resolve()
    if probe_directory is None or probe_directory.resolve() not in run_dir.parents:
        raise ValueError("capacity clock probes must belong to a workflow ancestor")
    return {
        "protocolVersion": 2,
        "anchorMonotonicSeconds": captured_mono + lead + trial.warmup_seconds,
        "capturedMonotonicSeconds": captured_mono,
        "capturedAtUtc": captured_at.isoformat(),
        "hostBootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "probeScope": "parent",
        "probeParentLevels": run_dir.parents.index(probe_directory.resolve()) + 1,
    }


def _write_schedule(
    trial: _Trial, urls: dict[str, dict[str, list[str]]], lead: float, clock
) -> tuple[SimpleNamespace, list[dict], datetime]:
    """Freeze the arrivals and the manifest the generator reads."""
    captured_at = datetime.now(UTC)
    captured_mono = time.monotonic()
    anchor = captured_at + timedelta(seconds=lead)
    run_id = "capacity:" + trial.run_dir.name
    parameters: dict[str, Any] = {"generator": {"warmupSeconds": trial.warmup_seconds}}
    if trial.settings.protocol_version == 2:
        parameters["logicalSchedule"] = _logical_schedule(
            trial, trial.inputs.resource(clock), lead, captured_at, captured_mono
        )
    trace = TraceArtifact(
        nodes=list(trial.effective),
        functions=trial.functions,
        period_seconds=trial.window_seconds,
        flow_quantum=1 / trial.window_seconds,
        seed=trial.settings.seed,
        payloads={
            name: trial.topology.function_settings[name].input
            for name in trial.functions
        },
        windows=[trial.effective],
    )
    schedule = request_schedule(
        trace,
        anchor=anchor,
        endpoints={
            node: trial.inputs.resource(trial.topology.endpoints[node])
            for node in trial.effective
        },
        run_id=run_id,
    )
    for row in schedule:
        runtimes = urls[row["origin"]][row["function"]]
        replica = int(row["originalId"].rsplit(":", 1)[1]) % len(runtimes)
        row.update(sdk=True, url=runtimes[replica] + "/invoke")
    write_immutable_artifact(trial.run_dir / "schedule.json", canonical_bytes(schedule))
    write_immutable_artifact(
        trial.run_dir / "manifest.json",
        canonical_bytes(
            {
                "purpose": "capacity-or-observer-only",
                "anchor": (
                    anchor + timedelta(seconds=trial.warmup_seconds)
                ).isoformat(),
                "period_seconds": trial.measurement_seconds,
                "run_id": run_id,
                "parameters": parameters,
            }
        ),
    )
    run = SimpleNamespace(
        topology=trial.topology,
        run_dir=trial.run_dir,
        runtime_replica_counts=trial.counts,
        settings=trial.settings,
        trace=trace,
        mode="capacity",
        sdk_request_targets={
            row["originalId"]: (row["origin"], row["function"], row["url"])
            for row in schedule
        },
    )
    return run, schedule, anchor


def _compensate(run_dir: Path, callback, *args) -> None:
    """Run one cleanup without hiding the error that caused it."""
    original = sys.exception()
    try:
        callback(*args)
    except Exception as error:
        if original is None:
            raise
        original.add_note(f"cleanup also failed: {error}")
        try:
            append_observation(run_dir / "cleanup-errors.jsonl", {"error": str(error)})
        except OSError as evidence_error:
            original.add_note(f"cleanup diagnostic unavailable: {evidence_error}")


def _drive(trial: _Trial, run, clock, *, telemetry: bool, lead: float) -> None:
    """Run the generator to its end under healthy observers, then collect proofs."""
    from nanolab.tasks.one_shot.experiment import (
        LiveEvidenceCollector,
        collect_runtime_evidence,
        export_run_resources,
        generator_rows,
    )

    run_dir, inputs = trial.run_dir, trial.inputs
    extra_budget = lead if lead > 2 else 0
    # A loadgen runs once: each trial deploys its own instance.
    resource = trial.topology.platform.loadgen(
        run_dir=run_dir, vus=512, duration=trial.window_seconds + extra_budget
    )
    with ExitStack() as stack:
        if telemetry:
            # Last out: the trial's window is exported after the load.
            stack.callback(_compensate, run_dir, export_run_resources, run)
        process = acquire_now(resource, inputs)
        stack.callback(_compensate, run_dir, release_now, resource, inputs, process)
        # Proven from the SDK after the trial: nothing here reads the journal.
        collector = LiveEvidenceCollector(run, inputs, receipts=False)
        stack.callback(_compensate, run_dir, collector.close)
        deadline = time.monotonic() + trial.window_seconds + 60 + extra_budget
        while process.poll() is None:
            inputs.resource(clock).require_healthy()
            collector.require_healthy()
            if time.monotonic() >= deadline:
                raise RuntimeError("capacity generator exceeded bounded drain")
            time.sleep(0.25)
        if process.returncode != 0:
            raise RuntimeError("capacity generator failed")
        collector.close()
    collect_runtime_evidence(run, inputs, generator_rows(run_dir / "generator.jsonl"))


def _classify(outcomes, proofs, *, emitted_ids, expected: str, node: str, name: str):
    """Split the outcomes into proven completions and known errors."""
    from nanolab.tasks.one_shot.experiment import classify_result

    completed, errors, durations, valid = set(), set(), [], True
    for row in outcomes:
        physical = proofs.get(row["originalId"], [])
        result = classify_result(row, expected=expected, physical=physical)
        if any(proof.get("function") != name for proof in physical):
            valid = False
            continue
        valid &= (
            row["statusCode"] != 200 or result["success"] or result["terminalError"]
        )
        if (
            result["success"]
            and row["originalId"] in emitted_ids
            and len(physical) == 1
            and physical[0].get("state") == "RELEASED"
            and physical[0].get("handlerStarted")
            and physical[0]["destination"] == node
        ):
            completed.add(row["originalId"])
            durations.append(physical[0]["occupancySeconds"])
        elif result["terminalError"]:
            errors.add(row["originalId"])
    return completed, errors, durations, valid


def _measure(
    trial: _Trial, node: str, name: str, planned: dict[str, dict], rows, proofs
) -> dict[str, Any]:
    """Measure one function on one node from its planned requests and proofs."""
    emitted, outcomes = (
        [row for row in rows if row["event"] == event and row["originalId"] in planned]
        for event in ("emitted", "result")
    )
    ids = {row["originalId"] for row in emitted}
    completed, errors, durations, valid_output = _classify(
        outcomes,
        proofs,
        emitted_ids=ids,
        expected=str(trial.value["outputs"][name]),
        node=node,
        name=name,
    )
    lateness = [
        row["emittedAt"] - planned[row["originalId"]]["scheduledAt"] for row in emitted
    ]
    duplicate = (
        len(emitted) != len(ids)
        or len(outcomes) != len({row["originalId"] for row in outcomes})
        or sum(len(proofs.get(original, ())) for original in planned) > len(completed)
    )
    service = trial.value["statistics"][f"{node}/{name}"]["meanSeconds"]
    measured = {
        "node": node,
        "replicas": trial.counts[node][name],
        "rate": trial.effective[node][name],
        "requestedRate": trial.rates[node].get(name, 0),
        "repetition": trial.repetition,
        "warmupSeconds": trial.warmup_seconds,
        "measurementSeconds": trial.measurement_seconds,
        "planned": len(planned),
        "emitted": len(emitted),
        "physicalCompletions": len(completed),
        "knownErrors": len(errors),
        "censored": len(ids - completed - errors),
        "generatorDeficit": len(set(planned) - ids),
        "validOutput": bool(
            valid_output
            and not duplicate
            and lateness
            and min(lateness) >= -0.001
            and max(lateness) <= 0.25
        ),
        "relativeServiceDrift": abs(sum(durations) / len(durations) / service - 1)
        if durations
        else 1.0,
        "maxArrivalLatenessSeconds": max(lateness) if lateness else None,
        "trialDirectory": str(trial.run_dir),
    }
    if not trial.scalar:
        measured.update(
            function=name, replicaVector=trial.counts[node], mix=trial.effective[node]
        )
    return measured


def _measurements(trial: _Trial, schedule, anchor: datetime) -> list[dict]:
    """Measure every active function after the warmup, then recheck its limits."""
    from nanolab.tasks.one_shot.experiment import generator_rows, physical_attempts
    from nanolab.tasks.one_shot.preflight import runtime_endpoint

    rows = generator_rows(trial.run_dir / "generator.jsonl")
    proofs: dict[str, list[dict]] = {}
    for proof in physical_attempts(trial.run_dir / "physical.jsonl"):
        proofs.setdefault(proof["originalId"], []).append(proof)
    measured_from = anchor.timestamp() + trial.warmup_seconds
    measurements = [
        _measure(
            trial,
            node,
            name,
            {
                row["originalId"]: row
                for row in schedule
                if row["origin"] == node
                and row["function"] == name
                and row["scheduledAt"] >= measured_from
            },
            rows,
            proofs,
        )
        for node, vector in trial.counts.items()
        for name, count in vector.items()
        if count
    ]
    if trial.settings.strict_memory:
        for node_id, vector in trial.counts.items():
            node = trial.topology.resources.nodes[node_id]
            for name, count in vector.items():
                for replica in range(1, count + 1):
                    _, observed = runtime_endpoint(
                        node, name, inputs=trial.inputs, replica=replica
                    )
                    trial.require_memory(node_id, name, replica, "after")(observed)
    write_immutable_artifact(
        trial.run_dir / "trial.json", canonical_bytes(measurements)
    )
    return measurements


@contextmanager
def _recorded_failure(run_dir: Path) -> Iterator[None]:
    """Keep the original error even during allocation, warmup or collection."""
    try:
        yield
    except BaseException as error:
        try:
            (run_dir / "failure.txt").write_text(str(error) + "\n")
        except OSError as evidence_error:
            error.add_note(f"failure diagnostic unavailable: {evidence_error}")
        raise


def run_capacity_trial(
    topology,
    settings,
    inputs,
    value,
    *,
    replicas: dict,
    rates: dict,
    repetition: int,
    run_dir: Path,
    clock,
    telemetry_enabled: bool | None = None,
    preload_lead_seconds: float | None = None,
    warmup_seconds: int = 30,
    measurement_seconds: int = 60,
) -> list[dict]:
    """Retain every request, reject missing proof, and compensate owned processes."""
    from nanolab.tasks.one_shot.experiment import LOADGEN_START_SECONDS

    if any(
        type(duration) is not int or duration <= 0
        for duration in (warmup_seconds, measurement_seconds)
    ):
        raise ValueError(
            "capacity warmup and measurement durations must be positive integers"
        )
    if preload_lead_seconds is not None and (
        not math.isfinite(preload_lead_seconds) or preload_lead_seconds < 2
    ):
        raise ValueError("capacity pre-load lead must be finite and >=2 seconds")
    run_dir.mkdir(parents=True, exist_ok=False)
    with _recorded_failure(run_dir):
        functions = list(topology.function_settings)
        scalar = all(type(count) is int for count in replicas.values())
        if scalar:
            if len(functions) != 1:
                raise ValueError("scalar capacity input has ambiguous function scope")
            replicas = {node: {functions[0]: count} for node, count in replicas.items()}
            rates = {node: {functions[0]: rate} for node, rate in rates.items()}
        if not replicas or set(replicas) != set(rates):
            raise ValueError("capacity node scope mismatch")
        node_settings, counts, effective = _capacity_vectors(
            topology,
            settings,
            functions,
            replicas,
            rates,
            warmup_seconds + measurement_seconds,
        )
        trial = _Trial(
            topology=topology,
            settings=settings,
            inputs=inputs,
            value=value,
            rates=rates,
            node_settings=node_settings,
            counts=counts,
            effective=effective,
            scalar=scalar,
            repetition=repetition,
            run_dir=run_dir,
            warmup_seconds=warmup_seconds,
            measurement_seconds=measurement_seconds,
        )
        urls = _start_replicas(trial)
        telemetry = (
            capacity_telemetry_enabled(settings)
            if telemetry_enabled is None
            else telemetry_enabled
        )
        lead = max(
            LOADGEN_START_SECONDS,
            preload_lead_seconds
            if preload_lead_seconds is not None
            else (45 if telemetry else 2),
        )
        run, schedule, anchor = _write_schedule(trial, urls, lead, clock)
        _drive(trial, run, clock, telemetry=telemetry, lead=lead)
        return _measurements(trial, schedule, anchor)
