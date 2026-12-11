"""Observe cached-image cold activation and genuine autoscaler dismissal."""

import asyncio
import json
import time
from pathlib import Path

import httpx

from nanolab.calibration.config import CalibrationConfig
from nanolab.calibration.managed import function_spec, validate_runtime
from nanolab.calibration.measurement import invoke


async def measure_lifecycle(
    config: CalibrationConfig,
    client: httpx.AsyncClient,
    api: str,
    sample_proxy: str,
    image: str,
    namespace: str,
    run_dir: Path,
    command,
) -> None:
    """Keep idle-time observations interval-censored and retain missing dismissals."""
    manifest = function_spec(
        config, image, namespace, 1, max(config.quotas), lifecycle=True
    )
    response = await client.post(api + "/v1/functions", json=manifest)
    response.raise_for_status()
    label = f"label=io.nanofaas.function={namespace}/calibration"
    previous_id = None
    with (run_dir / "lifecycle.jsonl").open("w") as output:
        for workload in config.workloads:
            payload = {
                "iterations": config.iterations if workload != "io" else 0,
                "working_set_bytes": config.working_set_bytes,
                "io_delay_ms": config.io_delay_ms if workload != "cpu" else 0,
            }
            for repetition in range(config.lifecycle_repetitions):
                print(
                    f"lifecycle: {workload} repetition={repetition}; "
                    "waiting for real scale-to-zero",
                    flush=True,
                )
                if command("docker", "ps", "-aq", "--filter", label):
                    raise RuntimeError(
                        "cold activation requires no existing function container"
                    )
                cold = await invoke(
                    client,
                    api + "/v1/functions/calibration:invoke",
                    payload,
                    time.monotonic(),
                )
                if cold["status"] != 200 or "service_ms" not in cold:
                    raise RuntimeError(f"cold activation failed: {cold}")
                identifiers = command(
                    "docker", "ps", "-aq", "--filter", label
                ).splitlines()
                if len(identifiers) != 1 or identifiers[0] == previous_id:
                    raise RuntimeError(
                        "cold activation did not create exactly one new container"
                    )
                identifier = identifiers[0]
                inspection = json.loads(command("docker", "inspect", identifier))[0]
                sample_url = (
                    sample_proxy + "/sample?target=" + inspection["Name"].lstrip("/")
                )
                sample = (await client.get(sample_url)).json()
                validate_runtime(
                    sample, config.function_cpus, max(config.quotas), config.memory_mib
                )
                warm = await invoke(
                    client,
                    api + "/v1/functions/calibration:invoke",
                    payload,
                    time.monotonic(),
                )
                if warm["status"] != 200 or "service_ms" not in warm:
                    raise RuntimeError(f"warm lifecycle probe failed: {warm}")
                idle_start = time.monotonic()
                last_present = 0.0
                observations = []
                vanished = None
                while time.monotonic() - idle_start < config.idle_timeout_s:
                    identifiers = command(
                        "docker", "ps", "-aq", "--filter", label
                    ).splitlines()
                    elapsed = time.monotonic() - idle_start
                    if not identifiers:
                        vanished = elapsed
                        break
                    last_present = elapsed
                    response = await client.get(sample_url)
                    if response.status_code == 200:
                        observations.append({"elapsed_s": elapsed, **response.json()})
                    await asyncio.sleep(2)
                record = {
                    "workload": workload,
                    "repetition": repetition,
                    "image_cached": True,
                    "concurrency": 1,
                    "quota": max(config.quotas),
                    "cold": cold,
                    "warm": warm,
                    "container": inspection,
                    "idle_origin": "last successful client response",
                    "idle_lower_bound_s": last_present,
                    "idle_upper_bound_s": vanished,
                    "right_censored": vanished is None,
                    "samples": observations,
                }
                output.write(json.dumps(record, allow_nan=False) + "\n")
                output.flush()
                if vanished is None:
                    raise RuntimeError(
                        "scale-to-zero not observed before idle timeout; "
                        "censored evidence retained"
                    )
                previous_id = identifier
    (await client.delete(api + "/v1/functions/calibration")).raise_for_status()
