"""Protocol and physical observations for the existing five Rust workloads."""

import math
from collections import defaultdict
from importlib.resources import files

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from nanolab.calibration.config import CalibrationConfig
from nanolab.tasks.one_shot.workload import WORKLOAD_NAMES


class RustCalibrationConfig(BaseModel):
    """Explicit grid; payloads remain the canonical one-shot catalogue inputs."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    workloads: list[str] = sorted(WORKLOAD_NAMES)
    concurrency: list[int] = [1, 4]
    quotas: list[float] = [0.5, 1.0]
    train_loads: list[float] = [0.2, 0.6, 0.9]
    test_loads: list[float] = [0.4, 0.75]
    train_repetitions: int = Field(default=2, ge=1, le=20)
    test_repetitions: int = Field(default=1, ge=1, le=20)
    duration_s: float = Field(default=20, ge=2, le=3600)
    minimum_arrivals: int = Field(default=60, ge=30, le=2000)
    warmup_requests: int = Field(default=10, ge=10, le=1000)
    memory_mib: int = Field(default=256, ge=128, le=4096)
    slo_ms: float = Field(default=1000, gt=0)
    cpu_stability_tolerance: float = Field(default=0.15, gt=0, le=0.5)
    lifecycle_repetitions: int = Field(default=1, ge=1, le=10)
    idle_timeout_s: float = Field(default=150, ge=90, le=600)
    seed: int = 20261116
    period_metrics: bool = False
    fixed_rps: dict[str, list[float]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_protocol(self):
        """Validate identity, uniqueness and the shared load envelope."""
        if not self.workloads or set(self.workloads) - WORKLOAD_NAMES:
            raise ValueError("use the five one-shot Rust workload names")
        for values in (
            self.workloads,
            self.concurrency,
            self.quotas,
            self.train_loads,
            self.test_loads,
        ):
            if len(set(values)) != len(values):
                raise ValueError("duplicate protocol values")
        # Share the local workflow's grid envelope checks, before allocating VMs.
        CalibrationConfig(
            control_plane_image="validation-only",
            concurrency=self.concurrency,
            quotas=self.quotas,
            train_loads=self.train_loads,
            test_loads=self.test_loads,
        )
        cells = {
            f"{w}/c{c}/s{q}"
            for w in self.workloads
            for c in self.concurrency
            for q in self.quotas
        }
        for cell, rates in self.fixed_rps.items():
            if (
                cell not in cells
                or not rates
                or len(set(rates)) != len(rates)
                or any(
                    not math.isfinite(rate)
                    or not self.minimum_arrivals / 3600 <= rate <= 500
                    or rate * self.duration_s > 50000
                    for rate in rates
                )
            ):
                raise ValueError(f"invalid fixed rate grid for {cell}")
        return self

    def payloads(self) -> dict[str, dict]:
        """Read the same immutable payloads used by multifunction one-shot."""
        preset = yaml.safe_load(
            files("nanolab")
            .joinpath(
                "assets/presets/scenarios/one-shot-multifunction-calibration.yaml"
            )
            .read_text()
        )["oneShot"]["functions"]
        return {name: preset[name + "-rust"]["input"] for name in self.workloads}


def physical_service(proof: dict, execution_id: str) -> float:
    """Return physical slot occupancy in ms; this includes SDK release overhead."""
    seconds = proof.get("occupancySeconds")
    if (
        proof.get("executionId") != execution_id
        or not proof.get("incarnation")
        or proof.get("state") != "RELEASED"
        or proof.get("handlerStarted") is not True
        or proof.get("responseStatus") != "success"
        or not isinstance(seconds, (int, float))
        or isinstance(seconds, bool)
        or not math.isfinite(seconds)
        or seconds <= 0
    ):
        raise ValueError("missing or inconsistent successful physical release proof")
    return seconds * 1000


def select_cpus(topology: dict) -> tuple[list[int], list[int], list[int]]:
    """Keep all guest-visible SMT siblings within the same resource partition."""
    groups = defaultdict(list)
    for row in topology["cpus"]:
        groups[(int(row["socket"]), int(row["core"]))].append(int(row["cpu"]))
    cores = [sorted(group) for _, group in sorted(groups.items())]
    if len(cores) < 4:
        raise ValueError("stack needs at least four distinct physical core groups")
    return (
        sorted(cores[0] + cores[1]),
        cores[2],
        sorted(cpu for core in cores[3:] for cpu in core),
    )
