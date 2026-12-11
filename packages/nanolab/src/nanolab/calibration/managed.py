"""Function manifests and verification of the resources NanoFaaS really applies."""

import math

from nanolab.calibration.config import CalibrationConfig


def function_spec(
    config: CalibrationConfig,
    image: str,
    namespace: str,
    concurrency: int,
    quota: float,
    *,
    lifecycle: bool,
) -> dict:
    """Declare fixed warm capacity or genuine internally managed scale-to-zero."""
    return {
        "name": "calibration",
        "image": image,
        "executionMode": "DEPLOYMENT",
        "concurrency": concurrency,
        "queueSize": 200,
        "maxRetries": 0,
        "timeoutMs": 10000,
        "resources": {
            "requests": {"cpu": quota, "memoryMiB": config.memory_mib},
            "limits": {"cpu": quota, "memoryMiB": config.memory_mib},
        },
        "env": {
            "NANOFAAS_MAX_CONCURRENT_HANDLERS": str(concurrency),
            "FUNCTION_HANDLER": "calibration",
            "CALIBRATION_IO_URL": f"http://{namespace}-io:8080",
            "GOMEMLIMIT": f"{int(config.memory_mib * 0.75)}MiB",
        },
        "scalingConfig": {
            "strategy": "INTERNAL" if lifecycle else "NONE",
            "minReplicas": 0 if lifecycle else 1,
            "maxReplicas": 1,
            "metrics": [{"type": "queue_depth", "target": "1"}],
        },
    }


def validate_runtime(
    sample: dict, cpus: list[int], quota: float, memory_mib: int
) -> None:
    """Fail closed if cgroup limits or guest affinity differ from the experiment."""
    amount, period = sample["cpu.max"].split()
    if amount == "max" or not math.isclose(float(amount) / float(period), quota):
        raise ValueError("actual CPU quota differs from the registered limit")
    actual = set()
    for item in sample["cpuset.cpus.effective"].split(","):
        ends = item.split("-")
        actual.update(range(int(ends[0]), int(ends[-1]) + 1))
    if actual != set(cpus):
        raise ValueError("actual guest CPU affinity differs from the protocol")
    if (
        sample["memory.max"] != str(memory_mib * 2**20)
        or sample["memory.swap.max"] != "0"
    ):
        raise ValueError("actual memory/swap limits differ from the protocol")
