"""Own a bounded Docker topology, retain evidence, and always clean up our IDs."""

import asyncio
import itertools
import json
import random
import statistics as st
import subprocess
import time
from contextlib import suppress
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

import httpx

from nanolab.calibration.analysis import analyze, stability
from nanolab.calibration.config import CalibrationConfig
from nanolab.calibration.lifecycle import measure_lifecycle
from nanolab.calibration.managed import function_spec, validate_runtime
from nanolab.calibration.measurement import arrivals, invoke, summarize
from nanolab.core.prometheus import parse_prometheus


def command(*argv: str, timeout: float = 180) -> str:
    """Run an argv without shell interpolation, failing with captured diagnostics."""
    completed = subprocess.run(
        argv, check=False, text=True, capture_output=True, timeout=timeout
    )
    if completed.returncode:
        raise RuntimeError(f"{argv[0]} failed: {completed.stderr[-4000:]}")
    return completed.stdout.strip()


def write_json(path: Path, value) -> None:
    """Write finite JSON evidence in the explicitly owned run directory."""
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def stage_probe(context: Path) -> dict[str, str]:
    """Stage the packaged Go module and identify its pinned SDK before building."""
    context.mkdir()
    assets = files("nanolab").joinpath("assets/calibration")
    for name in ("probe.go", "probe_test.go", "Dockerfile", "go.mod", "go.sum"):
        (context / name).write_bytes(assets.joinpath(name).read_bytes())

    module = "github.com/Nanofaas/nanofaas-sdks/sdks/go"
    manifest = (context / "go.mod").read_text().splitlines()
    for line in (context / "go.sum").read_text().splitlines():
        if line.startswith(module + " "):
            _, version, checksum = line.split()
            if f"require {module} {version}" in manifest:
                return {"module": module, "version": version, "checksum": checksum}
    raise ValueError("packaged probe is missing its Go SDK pin or checksum")


def build_probe(config: CalibrationConfig, context: Path, image: str) -> None:
    """Build and test only the staged probe sources."""
    command(
        "docker",
        "build",
        "--build-arg",
        f"BUILDER_IMAGE={config.builder_image}",
        "-t",
        image,
        str(context),
        timeout=600,
    )


def cpu_benchmark(image: str, cpus: list[int]) -> dict:
    """Measure each explicitly selected guest vCPU, never label it P or E."""
    return {
        str(cpu): json.loads(
            command(
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--label",
                f"nanolab.calibration={image.split(':')[0]}",
                f"--cpuset-cpus={cpu}",
                "--memory=64m",
                image,
                "bench",
            )
        )
        for cpu in cpus
    }


def cpu_usage(sample: dict) -> float:
    """Read actual cgroup v2 CPU usage in core-seconds."""
    return (
        float(
            dict(line.split() for line in sample["cpu.stat"].splitlines())["usage_usec"]
        )
        / 1e6
    )


def queue_mean(before: str, after: str, completed: int) -> float:
    """Use a same-cohort timer delta; require one queue sample per completion."""
    names = (
        "function_queue_wait_ms_seconds_count",
        "function_queue_wait_ms_seconds_sum",
    )
    a, b = parse_prometheus(before, names), parse_prometheus(after, names)
    count = b.get(names[0], 0) - a.get(names[0], 0)
    if completed < 1 or count != completed:
        raise ValueError(
            f"queue timer count {count} != physical completions {completed}"
        )
    return 1000 * (b[names[1]] - a.get(names[1], 0)) / count


async def wait_ready(client: httpx.AsyncClient, url: str) -> None:
    """Bound startup without accepting a process that merely exists."""
    for _ in range(120):
        try:
            if (await client.get(url)).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.5)
    raise RuntimeError(f"health timeout: {url}")


async def sample_for(client: httpx.AsyncClient, url: str, seconds: float) -> list[dict]:
    """Observe cgroups at the same frequency during idle and workload periods."""
    rows = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        response = await client.get(url)
        response.raise_for_status()
        rows.append({"time": time.monotonic(), **response.json()})
        await asyncio.sleep(0.1)
    return rows


async def campaign(config: CalibrationConfig, root: Path | None, run_dir: Path) -> None:
    """Collect randomized independent run blocks with fresh function containers."""
    prefix = "nanolab-cal-" + uuid4().hex[:10]
    image = prefix + ":probe"
    network = None
    cp = None
    owned = []
    hardware = {}

    def start(
        name: str,
        image_name: str,
        cpus: list[int],
        quota: float,
        memory: int,
        extra: list[str],
    ) -> str:
        identifier = command(
            "docker",
            "run",
            "-d",
            "--name",
            prefix + "-" + name,
            "--label",
            "nanolab.calibration=" + prefix,
            "--network",
            prefix,
            "--cpuset-cpus=" + ",".join(map(str, cpus)),
            "--cpu-period=100000",
            f"--cpu-quota={round(quota * 100000)}",
            f"--memory={memory}m",
            f"--memory-swap={memory}m",
            *extra,
            image_name,
        )
        owned.append(identifier)
        return identifier

    def port(identifier: str, number: int) -> str:
        mapping = json.loads(command("docker", "inspect", identifier))[0][
            "NetworkSettings"
        ]["Ports"][f"{number}/tcp"][0]
        return "http://127.0.0.1:" + mapping["HostPort"]

    try:
        docker_info = json.loads(command("docker", "info", "--format", "{{json .}}"))
        write_json(run_dir / "docker-info.json", docker_info)
        selected = config.function_cpus + config.platform_cpus + config.io_cpus
        if max(selected) >= docker_info["NCPU"]:
            raise ValueError("selected guest CPU ID exceeds this VM's CPU inventory")
        host = {}
        for key in (
            "hw.model",
            "hw.physicalcpu",
            "hw.perflevel0.physicalcpu",
            "hw.perflevel1.physicalcpu",
        ):
            with suppress(RuntimeError, FileNotFoundError):
                host[key] = command("sysctl", "-n", key)
        context = run_dir / "build"
        write_json(
            run_dir / "provenance.json",
            {
                "host": host,
                "nanofaas_commit": command("git", "-C", str(root), "rev-parse", "HEAD")
                if root is not None
                else None,
                "probe_sdk": stage_probe(context),
                "ambient_containers": [
                    json.loads(line)
                    for line in command("docker", "ps", "--format", "json").splitlines()
                ],
            },
        )
        build_probe(config, context, image)
        hardware["before"] = cpu_benchmark(image, config.function_cpus)
        write_json(run_dir / "hardware.json", hardware)
        if not stability(
            hardware["before"], hardware["before"], config.cpu_stability_tolerance
        )["valid"]:
            raise RuntimeError(
                "CPU preflight unstable: raw samples retained; campaign not started"
            )
        network = command("docker", "network", "create", prefix)
        io_id = command(
            "docker",
            "run",
            "-d",
            "--name",
            prefix + "-io",
            "--label",
            f"nanolab.calibration={prefix}",
            "--network",
            prefix,
            "--cpuset-cpus=" + ",".join(map(str, config.io_cpus)),
            "--cpus=1",
            "--memory=64m",
            "-p",
            "127.0.0.1::8080",
            "-e",
            f"CALIBRATION_NAMESPACE={prefix}",
            image,
            "io",
        )
        owned.append(io_id)
        cp = start(
            "cp",
            config.control_plane_image,
            config.platform_cpus,
            len(config.platform_cpus),
            768,
            [
                "--user=0:0",
                "-v",
                "/var/run/docker.sock:/var/run/docker.sock",
                "-p",
                "127.0.0.1::8080",
                "-p",
                "127.0.0.1::8081",
                *server_environment(
                    prefix,
                    config.function_cpus,
                    image_entrypoint(config.control_plane_image),
                ),
            ],
        )
        probe_id = json.loads(command("docker", "image", "inspect", image))[0]["Id"]
        sample_proxy = port(io_id, 8080)
        api, metrics = port(cp, 8080), port(cp, 8081) + "/actuator/prometheus"
        write_json(
            run_dir / "images.json",
            {
                "probe": json.loads(command("docker", "image", "inspect", image))[0],
                "control_plane": json.loads(
                    command("docker", "image", "inspect", config.control_plane_image)
                )[0],
            },
        )
        async with httpx.AsyncClient(
            timeout=15,
            limits=httpx.Limits(max_connections=512, max_keepalive_connections=512),
            trust_env=False,
        ) as client:
            await wait_ready(client, port(cp, 8081) + "/actuator/health")
            blocks = list(
                itertools.product(config.workloads, config.concurrency, config.quotas)
            )
            order_rng = random.Random(config.seed)  # nosec B311: experiment order
            order_rng.shuffle(blocks)
            run_number = 0
            for workload, concurrency, quota in blocks:
                for split, repetitions, loads in [
                    ("train", config.train_repetitions, config.train_loads),
                    ("test", config.test_repetitions, config.test_loads),
                ]:
                    for repetition in range(repetitions):
                        registration = await client.post(
                            api + "/v1/functions",
                            json=function_spec(
                                config,
                                probe_id,
                                prefix,
                                concurrency,
                                quota,
                                lifecycle=False,
                            ),
                        )
                        registration.raise_for_status()
                        identifiers = command(
                            "docker",
                            "ps",
                            "-aq",
                            "--filter",
                            f"label=io.nanofaas.function={prefix}/calibration",
                        ).splitlines()
                        if len(identifiers) != 1:
                            raise RuntimeError(
                                f"expected one managed container, found {identifiers}"
                            )
                        fn = identifiers[0]
                        inspection = json.loads(command("docker", "inspect", fn))[0]
                        sample_url = (
                            sample_proxy
                            + "/sample?target="
                            + inspection["Name"].lstrip("/")
                        )
                        await wait_ready(client, sample_url)
                        physical = (await client.get(sample_url)).json()
                        validate_runtime(
                            physical, config.function_cpus, quota, config.memory_mib
                        )
                        with (run_dir / "managed-containers.jsonl").open("a") as stream:
                            stream.write(json.dumps(inspection) + "\n")
                        payload = {
                            "iterations": config.iterations if workload != "io" else 0,
                            "working_set_bytes": config.working_set_bytes,
                            "io_delay_ms": config.io_delay_ms
                            if workload != "cpu"
                            else 0,
                        }
                        invoke_url = api + "/v1/functions/calibration:invoke"
                        baseline = []
                        warm_cpu_start = cpu_usage(
                            (await client.get(sample_url)).json()
                        )
                        for _ in range(config.warmup_requests):
                            observation = await invoke(
                                client, invoke_url, payload, time.monotonic()
                            )
                            if (
                                observation["status"] != 200
                                or "service_ms" not in observation
                            ):
                                raise RuntimeError(
                                    f"warmup missing handler proof: {observation}"
                                )
                            baseline.append(observation)
                            await asyncio.sleep(0.05)
                        base_service = st.mean(r["service_ms"] for r in baseline[-10:])
                        warm_cpu = (
                            cpu_usage((await client.get(sample_url)).json())
                            - warm_cpu_start
                        ) / config.warmup_requests
                        # Grid anchor only; CPU comes from counters, not wall time.
                        capacity = min(
                            concurrency * 1000 / base_service,
                            quota / max(warm_cpu, 1e-6),
                        )
                        observed_metrics = (await client.get(metrics)).text
                        if "sync_queue_depth" not in observed_metrics:
                            raise RuntimeError(
                                "control-plane image must include "
                                "active sync-queue metrics"
                            )
                        shuffled_loads = list(loads)
                        load_rng = random.Random(config.seed + run_number)  # nosec B311: experiment order
                        load_rng.shuffle(shuffled_loads)
                        for load in shuffled_loads:
                            run_number += 1
                            cell = run_dir / f"run-{run_number:04d}"
                            cell.mkdir()
                            print(
                                f"{cell.name}: {workload} c={concurrency} cpu={quota} "
                                f"{split} load={load}",
                                flush=True,
                            )
                            rate = load * capacity
                            duration = max(config.duration_s, 40 / rate)
                            if rate > 500 or rate * duration > 50000:
                                raise ValueError(
                                    "probe exceeds the bounded pilot load budget"
                                )
                            write_json(cell / "baseline.json", baseline)
                            (await client.post(sample_url)).raise_for_status()
                            idle = await sample_for(client, sample_url, 1.0)
                            idle_cpu_rate = (
                                cpu_usage(idle[-1]) - cpu_usage(idle[0])
                            ) / (idle[-1]["time"] - idle[0]["time"])
                            before_metrics = (await client.get(metrics)).text
                            before = {
                                "time": time.monotonic(),
                                **(await client.get(sample_url)).json(),
                            }
                            samples = []

                            async def monitor(samples=samples, sample_url=sample_url):
                                while True:
                                    samples.extend(
                                        await sample_for(client, sample_url, 0.1)
                                    )

                            sampling = asyncio.create_task(monitor())
                            try:
                                rows = await arrivals(
                                    client,
                                    invoke_url,
                                    payload,
                                    rate,
                                    duration,
                                    config.seed + run_number,
                                    cell / "requests.jsonl",
                                )
                            finally:
                                sampling.cancel()
                                with suppress(asyncio.CancelledError):
                                    await sampling
                            after = {
                                "time": time.monotonic(),
                                **(await client.get(sample_url)).json(),
                            }
                            after_metrics = (await client.get(metrics)).text
                            (cell / "metrics-before.txt").write_text(before_metrics)
                            (cell / "metrics-after.txt").write_text(after_metrics)
                            record_cell(
                                cell,
                                {
                                    "run": cell.name,
                                    "workload": workload,
                                    "concurrency": concurrency,
                                    "quota": quota,
                                    "split": split,
                                    "repetition": repetition,
                                    "load_fraction": load,
                                    "target_rps": rate,
                                    "duration_s": duration,
                                    "baseline_service_ms": base_service,
                                    **summarize(
                                        rows, len(rows), duration, config.slo_ms
                                    ),
                                },
                                usage={
                                    "idle": idle,
                                    "before": before,
                                    "after": after,
                                    "during": samples,
                                },
                                idle_cpu_rate=idle_cpu_rate,
                                metrics=(before_metrics, after_metrics),
                                max_active=after["max_active"],
                                mismatch=bool(after["active"])
                                or after["max_active"] > concurrency,
                            )
                        (
                            await client.delete(api + "/v1/functions/calibration")
                        ).raise_for_status()

            await measure_lifecycle(
                config, client, api, sample_proxy, probe_id, prefix, run_dir, command
            )
            hardware["after"] = cpu_benchmark(image, config.function_cpus)
            write_json(run_dir / "hardware.json", hardware)
    finally:
        cleanup(prefix, owned, network, cp, run_dir)


def record_cell(
    cell: Path,
    result: dict,
    *,
    usage: dict,
    idle_cpu_rate: float,
    metrics: tuple[str, str],
    max_active: int,
    mismatch: bool,
) -> None:
    """Add what the server and the guest measured to a cell's summary, and keep both."""
    write_json(cell / "samples.json", usage)
    idle, before, after = usage["idle"], usage["before"], usage["after"]
    try:
        result["queue_mean_ms"] = queue_mean(*metrics, result["success"])
    except ValueError as error:
        result["queue_mean_ms"] = None
        result["invalid_reasons"].append(str(error))
    idle_cpu = idle_cpu_rate * (after["time"] - before["time"])
    active_memory = [before, after, *usage["during"]]
    result.update(
        cpu_s_per_request=max(0, cpu_usage(after) - cpu_usage(before) - idle_cpu)
        / max(1, result["success"]),
        max_active=max_active,
        memory_peak_mib=max(int(s["memory.current"]) for s in active_memory) / 2**20,
        idle_memory_mib=st.mean(int(s["memory.current"]) for s in idle) / 2**20,
    )
    if mismatch:
        result["invalid_reasons"].append("physical concurrency or drain mismatch")
    queue, service = result["queue_mean_ms"], result["service_mean_ms"]
    result["congestion_ms"] = (
        queue + max(0, service - result["baseline_service_ms"])
        if queue is not None and service is not None
        else None
    )
    with (cell.parent / "summaries.jsonl").open("a") as stream:
        stream.write(json.dumps(result, allow_nan=False) + "\n")
    write_json(cell / "summary.json", result)


def cleanup(
    prefix: str, owned: list[str], network: str | None, cp: str | None, run_dir: Path
) -> None:
    """Remove owned resources, including containers that failed to start."""
    # Stop the owner before removing leftovers, so it cannot recreate them.
    cleanup_errors = []
    if cp is not None:
        with suppress(RuntimeError):
            command("docker", "stop", "-t", "5", cp)
    discovered = []
    for label in (
        f"nanolab.calibration={prefix}",
        f"io.nanofaas.function={prefix}/calibration",
    ):
        try:
            discovered.extend(
                command(
                    "docker", "ps", "-aq", "--filter", f"label={label}"
                ).splitlines()
            )
        except RuntimeError as error:
            cleanup_errors.append(str(error))
    for identifier in dict.fromkeys([*discovered, *reversed(owned)]):
        with suppress(RuntimeError):
            (run_dir / f"{identifier[:12]}.log").write_text(
                command("docker", "logs", identifier)
            )
        try:
            command("docker", "rm", "-f", identifier)
        except RuntimeError as error:
            cleanup_errors.append(str(error))
    if network:
        try:
            command("docker", "network", "rm", network)
        except RuntimeError as error:
            cleanup_errors.append(str(error))
    if cleanup_errors:
        write_json(run_dir / "cleanup-failures.json", cleanup_errors)
        raise RuntimeError("cleanup incomplete; inspect cleanup-failures.json")


def image_entrypoint(image: str) -> list[str]:
    """Return the process an image starts, empty when it declares none."""
    config = json.loads(command("docker", "image", "inspect", image))[0]["Config"]
    return config.get("Entrypoint") or []


def server_environment(
    prefix: str, function_cpus: list[int], entrypoint: list[str]
) -> list[str]:
    """Configure either server for one run: both read these variables."""
    settings = {
        "NANOFAAS_REGISTRY_PATH": "/tmp/functions.json",  # nosec B108 - in the container
        "NANOFAAS_METRICS_PROFILE": "advanced",
        "NANOFAAS_ADMISSION_PROFILE": "sync-queue",
        "SYNCQUEUE_ENABLED": "true",
        "SYNCQUEUE_ADMISSIONENABLED": "false",
        "NANOFAAS_CONTAINERLOCAL_RUNTIMEADAPTER": "docker-java",
        "NANOFAAS_CONTAINERLOCAL_STRICTMEMORY": "true",
        "NANOFAAS_CONTAINERLOCAL_NETWORKNAME": prefix,
        "NANOFAAS_CONTAINERLOCAL_NAMESPACE": prefix,
        "NANOFAAS_CONTAINERLOCAL_CPUSET": ",".join(map(str, function_cpus)),
        "NANOFAAS_CONTAINERLOCAL_CALLBACKURL": (
            f"http://{prefix}-cp:8080/v1/internal/executions"
        ),
    }
    if entrypoint and entrypoint[0].endswith("/java"):  # Rust rejects the variable
        settings["JAVA_TOOL_OPTIONS"] = "-Xms128m -Xmx512m"
    return [part for item in settings.items() for part in ("-e", "=".join(item))]


def collect(
    config: CalibrationConfig, run_dir: Path, nanofaas_root: Path | None = None
) -> dict:
    """Refuse to overwrite evidence; collect, then independently analyze it."""
    run_dir.mkdir(parents=True, exist_ok=False)
    write_json(run_dir / "config.json", config.model_dump())
    try:
        asyncio.run(campaign(config, nanofaas_root, run_dir))
    except BaseException as error:
        write_json(
            run_dir / "failure.json",
            {"error": str(error), "type": type(error).__name__},
        )
        raise
    return analyze(run_dir)
