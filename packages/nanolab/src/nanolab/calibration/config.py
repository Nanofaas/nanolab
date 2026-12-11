"""Explicit, bounded inputs for the local Docker calibration workflow."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CalibrationConfig(BaseModel):
    """Keep the test topology and statistical protocol in the run artifact."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    control_plane_image: str = Field(min_length=1)
    builder_image: str = "golang:1.27"
    function_cpus: list[int] = [0, 1]
    platform_cpus: list[int] = [2, 3]
    io_cpus: list[int] = [4]
    concurrency: list[int] = [1, 4]
    quotas: list[float] = [0.5, 1.0]
    workloads: list[str] = ["cpu", "io", "mixed"]
    train_loads: list[float] = [0.15, 0.5, 0.85]
    test_loads: list[float] = [0.35, 0.65]
    train_repetitions: int = Field(default=2, ge=1, le=20)
    test_repetitions: int = Field(default=1, ge=1, le=20)
    duration_s: float = Field(default=10, ge=2, le=3600)
    warmup_requests: int = Field(default=30, ge=10, le=1000)
    iterations: int = Field(default=10_000_000, ge=1, le=100_000_000)
    working_set_bytes: int = Field(default=1_048_576, ge=0, le=16_777_216)
    io_delay_ms: int = Field(default=40, ge=1, le=1000)
    memory_mib: int = Field(default=128, ge=64, le=4096)
    slo_ms: float = Field(default=200, gt=0)
    cpu_stability_tolerance: float = Field(default=0.15, gt=0, le=0.5)
    lifecycle_repetitions: int = Field(default=1, ge=1, le=10)
    idle_timeout_s: float = Field(default=150, ge=90, le=600)
    seed: int = 20261116

    @model_validator(mode="after")
    def check_protocol(self):
        """Reject unsupported domains before creating any Docker resources."""
        sets = [self.function_cpus, self.platform_cpus, self.io_cpus]
        flattened = [cpu for group in sets for cpu in group]
        if any(not group for group in sets) or any(cpu < 0 for cpu in flattened):
            raise ValueError("CPU sets must be nonempty and nonnegative")
        if len(set(flattened)) != len(flattened):
            raise ValueError("CPU sets must be disjoint, without duplicate IDs")
        if not self.concurrency or any(c < 1 or c > 8 for c in self.concurrency):
            raise ValueError("concurrency must be between 1 and 8")
        if not self.quotas or any(
            q <= 0 or q > len(self.function_cpus) for q in self.quotas
        ):
            raise ValueError("quota must fit the function CPU set")
        if not self.workloads or set(self.workloads) - {"cpu", "io", "mixed"}:
            raise ValueError("workloads must be cpu, io or mixed")
        if len(set(self.train_loads)) < 2 or not self.test_loads:
            raise ValueError("need two distinct training loads and validation loads")
        if any(x <= 0 or x > 2 for x in self.train_loads + self.test_loads):
            raise ValueError("load fractions must be in (0, 2]")
        if any(
            not min(self.train_loads) < x < max(self.train_loads)
            for x in self.test_loads
        ):
            raise ValueError("validation loads must be inside the training envelope")
        return self
