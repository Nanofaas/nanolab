"""Stack-side Rust calibration; all invocations originate on the dedicated VM."""

import asyncio
import itertools
import json
import os
import random
import statistics as st
import sys
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import httpx

from nanolab.calibration.analysis import analyze, stability
from nanolab.calibration.managed import validate_runtime
from nanolab.calibration.measurement import summarize
from nanolab.calibration.runner import (
    cleanup,
    command,
    cpu_usage,
    queue_mean,
    wait_ready,
    write_json,
)
from nanolab.calibration.rust import (
    RustCalibrationConfig,
    physical_service,
    select_cpus,
)
from nanolab.core.prometheus import parse_prometheus

CGROUP_FILES = (
    "cpu.stat",
    "cpu.max",
    "memory.current",
    "memory.peak",
    "memory.events",
    "memory.max",
    "memory.swap.max",
    "cpuset.cpus.effective",
)


def benchmark(cpus: list[int]) -> dict:
    """Measure a native hashlib CPU kernel on each selected guest CPU."""
    code = (
        "import hashlib,json,time; samples=[]\n"
        "for _ in range(8):\n"
        " t=time.monotonic(); hashlib.pbkdf2_hmac('sha256',b'nanolab',b'cpu',500000); "
        "samples.append(time.monotonic()-t)\n"
        "print(json.dumps(samples[1:]))\n"
    )
    return {
        str(cpu): json.loads(
            command("taskset", "-c", str(cpu), sys.executable, "-c", code)
        )
        for cpu in cpus
    }


def manifest(
    config: RustCalibrationConfig,
    workload: str,
    image: str,
    concurrency: int,
    quota: float,
    *,
    lifecycle: bool = False,
) -> dict:
    """Register a concurrent managed server with an explicit resource budget."""
    return {
        "name": "calibration",
        "image": image,
        "executionMode": "DEPLOYMENT",
        "concurrency": concurrency,
        "queueSize": 200,
        "maxRetries": 0,
        "timeoutMs": 60000,
        "resources": {
            kind: {"cpu": quota, "memoryMiB": config.memory_mib}
            for kind in ("requests", "limits")
        },
        "env": {
            "FUNCTION_HANDLER": workload,
            "NANOFAAS_MAX_CONCURRENT_HANDLERS": str(concurrency),
            "NANOFAAS_OCCUPANCY_RETENTION": "3600000",
            "NANOFAAS_OCCUPANCY_MAX_TERMINAL_RECORDS": "100000",
        },
        "scalingConfig": {
            "strategy": "INTERNAL" if lifecycle else "NONE",
            "minReplicas": 0 if lifecycle else 1,
            "maxReplicas": 1,
            "metrics": [{"type": "queue_depth", "target": "1"}],
        },
    }


class ManagedFunction:
    """Read cgroups from the host and the SDK's occupancy from its private bridge."""

    def __init__(self, prefix: str):
        """Resolve the one container owned by the control plane."""
        identifiers = command(
            "docker",
            "ps",
            "-aq",
            "--filter",
            f"label=io.nanofaas.function={prefix}/calibration",
        ).splitlines()
        if len(identifiers) != 1:
            raise RuntimeError(f"expected one managed function: {identifiers}")
        self.inspection = json.loads(command("docker", "inspect", identifiers[0]))[0]
        self.identifier = self.inspection["Id"]
        pid = self.inspection["State"]["Pid"]
        relative = Path(f"/proc/{pid}/cgroup").read_text().strip().split("::", 1)[1]
        self.cgroup = Path("/sys/fs/cgroup") / relative.lstrip("/")
        address = self.inspection["NetworkSettings"]["Networks"][prefix]["IPAddress"]
        self.url = f"http://{address}:8080"

    def sample(self) -> dict:
        """Read host cgroup counters without launching a process per sample."""
        return {
            "time": time.monotonic(),
            "guest_stat": Path("/proc/stat").read_text(),
            **{name: (self.cgroup / name).read_text().strip() for name in CGROUP_FILES},
        }

    async def active(self, client: httpx.AsyncClient) -> int:
        """Read physical handler occupancy from the SDK."""
        response = await client.get(self.url + "/runtime/status")
        response.raise_for_status()
        return int(response.json()["activeHandlers"])

    async def prove(self, client: httpx.AsyncClient, rows: list[dict]) -> None:
        """Attach terminal physical proof without hiding missing observations."""
        for row in rows:
            if row["status"] != 200 or not row.get("execution_id"):
                continue
            response = await client.get(
                self.url + "/runtime/executions/" + row["execution_id"]
            )
            try:
                response.raise_for_status()
                row["proof"] = response.json()
                row["service_ms"] = physical_service(row["proof"], row["execution_id"])
                row["io_ms"] = 0.0
            except (ValueError, httpx.HTTPError) as error:
                row["proof_error"] = str(error)


async def sample_window(
    fn, client, seconds: float, *, interval: float = 0.05
) -> list[dict]:
    """Use the same diagnostic traffic in the idle and loaded accounting windows."""
    rows = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        rows.append({**fn.sample(), "active": await fn.active(client)})
        await asyncio.sleep(interval)
    return rows


async def campaign(
    config: RustCalibrationConfig, loadgen: str, token: str, run_dir: Path
) -> None:
    """Measure disjoint training, validation and scale-to-zero cohorts."""
    run_dir.mkdir(parents=True, exist_ok=False)
    topology = json.loads(command("lscpu", "-J", "-e=CPU,CORE,SOCKET"))
    function_cpus, platform_cpus, observer_cpus = select_cpus(topology)
    os.sched_setaffinity(0, observer_cpus)
    write_json(
        run_dir / "config.json",
        {
            **config.model_dump(),
            "function_cpus": function_cpus,
            "platform_cpus": platform_cpus,
            "io_cpus": observer_cpus,
            "payloads": config.payloads(),
            "service_definition": (
                "Rust SDK physical slot occupancy, including release overhead"
            ),
            "active_definition": (
                "sampled physical active handlers, 50 ms target period"
            ),
        },
    )
    write_json(run_dir / "hardware-topology.json", topology)
    (run_dir / "lscpu.txt").write_text(command("lscpu"))
    write_json(
        run_dir / "docker-info.json",
        json.loads(command("docker", "info", "--format", "{{json .}}")),
    )
    hardware = {"before": benchmark(function_cpus)}
    write_json(run_dir / "hardware.json", hardware)
    if not stability(
        hardware["before"], hardware["before"], config.cpu_stability_tolerance
    )["valid"]:
        raise RuntimeError("unstable CPUs before measurement")
    prefix = "nanolab-cal-" + uuid4().hex[:10]
    network = cp = None
    owned = []
    api, metrics = "http://127.0.0.1:8080", "http://127.0.0.1:8081/actuator/prometheus"
    image = json.loads(
        command("docker", "image", "inspect", "nanolab-calibration-rust")
    )[0]["Id"]
    write_json(
        run_dir / "images.json",
        {
            name: json.loads(command("docker", "image", "inspect", name))[0]
            for name in ("nanolab-calibration-rust", "nanolab-calibration-cp")
        },
    )
    try:
        network = command("docker", "network", "create", prefix)
        java = " ".join(
            [
                "-Xms128m -Xmx512m",
                "-Dnanofaas.admission.profile=sync-queue",
                "-Dsync-queue.enabled=true",
                "-Dsync-queue.admission-enabled=false",
                "-Dnanofaas.deployment.default-backend=container-local",
                "-Dnanofaas.container-local.runtime-adapter=docker-java",
                "-Dnanofaas.container-local.strict-memory=true",
                f"-Dnanofaas.container-local.network-name={prefix}",
                f"-Dnanofaas.container-local.namespace={prefix}",
                "-Dnanofaas.container-local.cpuset="
                + ",".join(map(str, function_cpus)),
                f"-Dnanofaas.container-local.callback-url=http://{prefix}-cp:8080/v1/internal/executions",
            ]
        )
        cp = command(
            "docker",
            "run",
            "-d",
            "--name",
            prefix + "-cp",
            "--network",
            prefix,
            "--label",
            "nanolab.calibration=" + prefix,
            "--user=0:0",
            "--cpuset-cpus=" + ",".join(map(str, platform_cpus)),
            "--cpus=" + str(len(platform_cpus)),
            "--memory=1g",
            "--memory-swap=1g",
            "-v",
            "/var/run/docker.sock:/var/run/docker.sock",
            "-p",
            "8080:8080",
            "-p",
            "127.0.0.1:8081:8081",
            "-e",
            "NANOFAAS_REGISTRY_PATH=/tmp/functions.json",
            "-e",
            "NANOFAAS_METRICS_PROFILE=advanced",
            "-e",
            "SYNC_QUEUE_ENABLED=true",
            "-e",
            "JAVA_TOOL_OPTIONS=" + java,
            "nanolab-calibration-cp",
        )
        owned.append(cp)
        async with httpx.AsyncClient(timeout=65, trust_env=False) as client:
            await wait_ready(client, "http://127.0.0.1:8081/actuator/health")

            async def job(payload, *, rate=None, duration=None, seed=0):
                request = {
                    "id": uuid4().hex,
                    "mode": "single" if rate is None else "arrivals",
                    "payload": payload,
                    "rate": rate,
                    "duration": duration,
                    "seed": seed,
                }
                response = await client.post(
                    loadgen,
                    json=request,
                    headers={"Authorization": "Bearer " + token},
                    timeout=(duration or 0) + 90,
                )
                response.raise_for_status()
                result = response.json()
                rows = result["rows"]
                if config.period_metrics and rate is not None:
                    for row in rows:
                        row["wall_minus_monotonic"] = result["wall_minus_monotonic"]
                return rows

            async def register(workload, concurrency, quota, *, lifecycle=False):
                body = manifest(
                    config, workload, image, concurrency, quota, lifecycle=lifecycle
                )
                (await client.post(api + "/v1/functions", json=body)).raise_for_status()
                with (run_dir / "manifests.jsonl").open("a") as stream:
                    stream.write(json.dumps(body) + "\n")

            async def remove():
                (
                    await client.delete(api + "/v1/functions/calibration")
                ).raise_for_status()

            blocks = list(
                itertools.product(config.workloads, config.concurrency, config.quotas)
            )
            random.Random(config.seed).shuffle(blocks)  # nosec B311: reproducible experiment
            number = 0
            for workload, concurrency, quota in blocks:
                payload = config.payloads()[workload]
                fixed_rates = config.fixed_rps.get(
                    f"{workload}/c{concurrency}/s{quota}"
                )
                if config.fixed_rps and fixed_rates is None:
                    continue
                passes = (
                    ("train", config.train_repetitions, config.train_loads),
                    ("test", config.test_repetitions, config.test_loads),
                )
                if fixed_rates is not None:
                    passes = (("train", config.train_repetitions, fixed_rates),)
                for split, repetitions, loads in passes:
                    for repetition in range(repetitions):
                        await register(workload, concurrency, quota)
                        fn = ManagedFunction(prefix)
                        await wait_ready(client, fn.url + "/health")
                        validate_runtime(
                            fn.sample(), function_cpus, quota, config.memory_mib
                        )
                        with (run_dir / "managed-containers.jsonl").open("a") as stream:
                            stream.write(json.dumps(fn.inspection) + "\n")
                        baseline = []
                        start_cpu = cpu_usage(fn.sample())
                        for _ in range(config.warmup_requests):
                            baseline.extend(await job(payload))
                        warm_cpu = (
                            cpu_usage(fn.sample()) - start_cpu
                        ) / config.warmup_requests
                        await fn.prove(client, baseline)
                        if any("service_ms" not in row for row in baseline):
                            raise RuntimeError("warmup missing physical success proof")
                        if any(
                            row.get("output") != baseline[0].get("output")
                            for row in baseline
                        ):
                            raise RuntimeError("nondeterministic Rust checksum")
                        baseline_service = st.mean(
                            row["service_ms"] for row in baseline
                        )
                        capacity = min(
                            concurrency * 1000 / baseline_service,
                            quota / max(warm_cpu, 1e-6),
                        )
                        levels = list(loads)
                        random.Random(config.seed + number).shuffle(levels)  # nosec B311: reproducible order
                        for load in levels:
                            number += 1
                            cell = run_dir / f"run-{number:04d}"
                            cell.mkdir()
                            rate = load if fixed_rates is not None else load * capacity
                            print(
                                f"{cell.name} {workload} c={concurrency} cpu={quota} "
                                f"{split} target_rps={rate:.4f}",
                                flush=True,
                            )
                            duration = max(
                                config.duration_s, config.minimum_arrivals / rate
                            )
                            write_json(cell / "baseline.json", baseline)
                            idle = await sample_window(fn, client, 1.0)
                            idle_rate = (cpu_usage(idle[-1]) - cpu_usage(idle[0])) / (
                                idle[-1]["time"] - idle[0]["time"]
                            )
                            before_metrics = (await client.get(metrics)).text
                            before = fn.sample()
                            samples = []

                            async def monitor(fn=fn, samples=samples):
                                while True:
                                    samples.extend(await sample_window(fn, client, 0.1))

                            series = []

                            async def observe_periods(fn=fn, series=series):
                                names = (
                                    "function_queue_depth",
                                    "function_inFlight",
                                    "function_queue_wait_ms_seconds_count",
                                    "function_queue_wait_ms_seconds_sum",
                                )
                                while True:
                                    scrape = await client.get(metrics)
                                    scrape.raise_for_status()
                                    values = parse_prometheus(scrape.text, names)
                                    if values.keys() != set(names):
                                        raise ValueError("incomplete period metrics")
                                    series.append(
                                        {
                                            "wall": time.time(),
                                            "cpu_s": cpu_usage(fn.sample()),
                                            **values,
                                        }
                                    )
                                    await asyncio.sleep(0.5)

                            telemetry = (
                                asyncio.create_task(observe_periods())
                                if config.period_metrics
                                else None
                            )
                            sampling = asyncio.create_task(monitor())
                            try:
                                rows = await job(
                                    payload,
                                    rate=rate,
                                    duration=duration,
                                    seed=config.seed + number,
                                )
                            finally:
                                sampling.cancel()
                                with suppress(asyncio.CancelledError):
                                    await sampling
                                if telemetry is not None:
                                    telemetry.cancel()
                                    with suppress(asyncio.CancelledError):
                                        await telemetry
                                    write_json(cell / "period-metrics.json", series)
                            after = fn.sample()
                            after_metrics = (await client.get(metrics)).text
                            await fn.prove(client, rows)
                            for row in rows:
                                if row["status"] == 200 and row.get(
                                    "output"
                                ) != baseline[0].get("output"):
                                    row.pop("service_ms", None)
                                    row["output_error"] = (
                                        "checksum differs from warm reference"
                                    )
                            (cell / "requests.jsonl").write_text(
                                "".join(json.dumps(row) + "\n" for row in rows)
                            )
                            (cell / "metrics-before.txt").write_text(before_metrics)
                            (cell / "metrics-after.txt").write_text(after_metrics)
                            write_json(
                                cell / "samples.json",
                                {
                                    "idle": idle,
                                    "before": before,
                                    "after": after,
                                    "during": samples,
                                },
                            )
                            result = {
                                "run": cell.name,
                                "workload": workload,
                                "concurrency": concurrency,
                                "quota": quota,
                                "split": split,
                                "repetition": repetition,
                                "load_fraction": None
                                if fixed_rates is not None
                                else load,
                                "target_rps": rate,
                                "duration_s": duration,
                                "baseline_service_ms": baseline_service,
                                **summarize(rows, len(rows), duration, config.slo_ms),
                            }
                            try:
                                result["queue_mean_ms"] = queue_mean(
                                    before_metrics, after_metrics, result["success"]
                                )
                            except ValueError as error:
                                result["queue_mean_ms"] = None
                                result["invalid_reasons"].append(str(error))
                            maximum = max((s["active"] for s in samples), default=0)
                            result.update(
                                cpu_s_per_request=max(
                                    0,
                                    cpu_usage(after)
                                    - cpu_usage(before)
                                    - idle_rate * (after["time"] - before["time"]),
                                )
                                / max(1, result["success"]),
                                max_active=maximum,
                                memory_peak_mib=max(
                                    int(s["memory.current"])
                                    for s in [before, after, *samples]
                                )
                                / 2**20,
                                idle_memory_mib=st.mean(
                                    int(s["memory.current"]) for s in idle
                                )
                                / 2**20,
                            )
                            if (
                                not maximum
                                or maximum > concurrency
                                or await fn.active(client)
                            ):
                                result["invalid_reasons"].append(
                                    "physical concurrency or drain mismatch"
                                )
                            result["congestion_ms"] = (
                                result["queue_mean_ms"]
                                + max(0, result["service_mean_ms"] - baseline_service)
                                if result["queue_mean_ms"] is not None
                                and result["service_mean_ms"] is not None
                                else None
                            )
                            write_json(cell / "summary.json", result)
                            with (run_dir / "summaries.jsonl").open("a") as stream:
                                stream.write(json.dumps(result, allow_nan=False) + "\n")
                        await remove()

            for workload in [] if config.fixed_rps else config.workloads:
                await register(workload, 1, max(config.quotas), lifecycle=True)
                for repetition in range(config.lifecycle_repetitions):
                    label = f"label=io.nanofaas.function={prefix}/calibration"
                    if command("docker", "ps", "-aq", "--filter", label):
                        raise RuntimeError(
                            "cold probe requires zero function containers"
                        )
                    print(f"lifecycle {workload} repetition={repetition}", flush=True)
                    cold = await job(config.payloads()[workload])
                    fn = ManagedFunction(prefix)
                    await fn.prove(client, cold)
                    warm = await job(config.payloads()[workload])
                    origin = time.monotonic()
                    await fn.prove(client, warm)
                    if any("service_ms" not in row for row in cold + warm):
                        raise RuntimeError(
                            "lifecycle probe lacks successful physical proof"
                        )
                    validate_runtime(
                        fn.sample(),
                        function_cpus,
                        max(config.quotas),
                        config.memory_mib,
                    )
                    samples, lower, upper = [], 0.0, None
                    while time.monotonic() - origin < config.idle_timeout_s:
                        present = command("docker", "ps", "-aq", "--filter", label)
                        elapsed = time.monotonic() - origin
                        if not present:
                            upper = elapsed
                            break
                        lower = elapsed
                        with suppress(FileNotFoundError):
                            samples.append({**fn.sample(), "elapsed_s": elapsed})
                        await asyncio.sleep(2)
                    row = {
                        "workload": workload,
                        "repetition": repetition,
                        "image_cached": True,
                        "concurrency": 1,
                        "quota": max(config.quotas),
                        "cold": cold[0],
                        "warm": warm[0],
                        "container": fn.inspection,
                        "idle_origin": (
                            "stack receipt of loadgen warm completion acknowledgement"
                        ),
                        "idle_lower_bound_s": lower,
                        "idle_upper_bound_s": upper,
                        "right_censored": upper is None,
                        "samples": samples,
                    }
                    with (run_dir / "lifecycle.jsonl").open("a") as stream:
                        stream.write(json.dumps(row) + "\n")
                await remove()
            hardware["after"] = benchmark(function_cpus)
            write_json(run_dir / "hardware.json", hardware)
    finally:
        cleanup(prefix, owned, network, cp, run_dir)


if __name__ == "__main__":
    config_path, endpoint, token_path, output = sys.argv[1:]
    directory = Path(output)
    try:
        config = RustCalibrationConfig.model_validate_json(
            Path(config_path).read_text()
        )
        asyncio.run(
            campaign(
                config,
                endpoint,
                Path(token_path).read_text().strip(),
                directory,
            )
        )
        if not config.fixed_rps:
            analyze(directory)
    except BaseException as error:
        directory.mkdir(parents=True, exist_ok=True)
        write_json(
            directory / "failure.json",
            {"error": str(error), "type": type(error).__name__},
        )
        raise
