"""The scenario file: what a workflow runs and how the load is shaped.

`ScenarioConfig` is the validated form of a `scenarios/*.yaml`. Which fields are
required, and which combinations are legal, depend on the workflow and the load
profile, so an incoherent scenario is rejected at parse time rather than
discovered mid-run.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from nanolab.config.contract import ContractConfig
from nanolab.config.experiment_01 import EXPERIMENT_01_FUNCTION, Experiment01Protocol
from nanolab.config.experiment_02 import EXPERIMENT_02_FUNCTION, Experiment02Protocol
from nanolab.config.heap_analysis import HeapAnalysisConfig
from nanolab.config.idle_reactivation import IdleReactivationConfig
from nanolab.config.module_cost import ModuleCostConfig
from nanolab.config.offload_experiment import OffloadExperimentConfig
from nanolab.config.one_shot import OneShotConfig
from nanolab.config.soak import RolePolicy, SoakConfig

WorkflowName = Literal[
    "module-cost",
    "idle-reactivation",
    "one-shot-calibration",
    "one-shot-qualification",
    "one-shot-experiment",
    "contract",
    "validate",
    "cli",
    "loadtest",
    "offload",
    "offload-loadtest",
    "release",
    "soak",
    "heap-analysis",
]
BackendName = Literal["container", "containerd", "k8s"]
BuildStrategy = Literal["docker", "buildpack"]
AutoscalingStrategy = Literal["INTERNAL", "HPA"]


# The one key in `resources` that is not a function. The control plane's limits
# are otherwise unreachable from a scenario: nothing sets them, so the chart
# default of one core applies to every load test, and that single core was the
# ceiling a whole investigation spent itself finding.
CONTROL_PLANE_RESOURCES = "control-plane"


class ResourceQuantity(BaseModel):
    """One CPU or memory amount, in the units the chart uses.

    Either field may be left unset, so a quantity can carry a CPU ask, a memory
    ask, or both.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    cpu: float | None = Field(default=None, gt=0, multiple_of=0.001)
    memory_mib: int | None = Field(default=None, alias="memoryMiB", gt=0)


class ResourceSpec(BaseModel):
    """One function's or the control plane's requests and limits.

    Either half may be omitted; when both are present the validator keeps the
    request at or below the limit.
    """

    model_config = ConfigDict(extra="forbid")

    requests: ResourceQuantity | None = None
    limits: ResourceQuantity | None = None

    @model_validator(mode="after")
    def requests_within_limits(self) -> ResourceSpec:
        """Reject a spec whose request exceeds its limit.

        Only the fields both halves set are compared, so a request without a
        limit — or a limit without a request — passes through untouched.
        """
        if self.requests is None or self.limits is None:
            return self
        for field in ("cpu", "memory_mib"):
            request = getattr(self.requests, field)
            limit = getattr(self.limits, field)
            if request is not None and limit is not None and request > limit:
                raise ValueError("resource request must not exceed limit")
        return self


class ReleaseConfig(BaseModel):
    """Release-specific settings embedded in the scenario file."""

    model_config = ConfigDict(extra="forbid")

    version: str
    profile: str = "azure-d8s-v5+d2s-v5-amd64-native-loadtest-v1"
    max_parallelism: int = Field(default=4, gt=0)
    benchmark_runs: int = Field(default=3, ge=1)
    benchmark_scenario: str = "autoscaling-cycle-k8s.yaml"
    throughput_max_loss_percent: float = Field(default=10.0, ge=0)
    p95_max_increase_percent: float = Field(default=15.0, ge=0)
    error_rate_max: float = Field(default=0.30, ge=0, le=1)


# SOJOURN decides from what the caller experiences — queue wait plus service —
# where the other two decide from service time alone. Comparing it against
# ADAPTIVE_PER_POD isolates the signal, since both govern one function at a time
# and neither divides a budget.
ConcurrencyMode = Literal["ADAPTIVE_PER_POD", "BUDGETED", "SOJOURN", "FIXED"]
# `burst` is the two-function profile: variable closed-loop load calibrated to
# fill the queue without automatically overflowing it, so queue depth, queue
# wait and rejections are readings about the controller rather than about how
# hard the generator was told to push.
# `openloop` schedules arrivals by the clock instead of holding one request per VU.
# Under `burst` the number in the system is pinned by the generator, so queue depth is
# VUs minus limit and no controller can move it by more than a few percent — which is
# why two controllers reading different signals produced end-to-end p95 within 2% of
# each other. Only with open arrivals does the wait become something a limit changes.
# `comparison` is the profile for telling control-plane BUILDS apart rather than
# controllers: open arrivals shaped as warm/climb/hold/spike/recover/climb/spike/drain,
# driving two functions at once. A flat rate is the one regime where the builds are
# hardest to distinguish — a JIT reaches its peak and stays there, and a native image
# starts at its own — so the differences live in the transitions.
# `experiment-01` measures what the control plane costs in front of ONE function,
# on a calendar of constant-rate plateaux declared in its `experiment01` block.
# `experiment-02` sends the same calendar to complete platforms on Docker, each
# under the CPU/memory budgets declared in its `experiment02` block.
LoadProfile = Literal[
    "quick",
    "standard",
    "stress",
    "custom",
    "function-runtime",
    "cycle",
    "saturation",
    "burst",
    "openloop",
    "comparison",
    "mixed",
    "experiment-01",
    "experiment-02",
]
# Which control-plane build to run. `native` uses a GraalVM image compiled
# beforehand by `scripts/native-java-image.sh control-plane`, so the run does not
# rebuild it — measured at rest, the JVM build held 212 MiB against the native
# build's 31 MiB, and started in 1.59s against 0.14s.
ControlPlaneRuntime = Literal["jvm", "native"]
# Which repository-owned corpus the load generator sends, from
# `functions/test-data/<family>/performance-<profile>.json` in the nanoFaaS checkout.
# For word-stats those are 100, 5,000 and 50,000 words per input.
#
# Unset keeps the generator's own built-in sentences, which are ~20 words. That is
# almost no work, and it is why a run can look like it is loading a function while
# leaving it idle: capping the function's CPU changes nothing when there is nothing
# to compute. A scenario whose verdict depends on the function actually being busy
# should say so here rather than hope the host is slow enough.
PayloadProfile = Literal["small", "medium", "large"]


_MIB = 1024 * 1024
# The options each self-contained workflow reads. Any other option a scenario
# sets is refused rather than silently ignored.
_ONE_SHOT_OPTIONS = frozenset(
    {
        "workflow",
        "backend",
        "functions",
        "one_shot",
        "recipe_profile",
        "control_plane_runtime",
        "control_plane_image",
        "function_images",
    }
)
_CONTRACT_OPTIONS = frozenset({"workflow", "backend", "functions", "contract", "build"})
_SOAK_OPTIONS = frozenset(
    {"workflow", "backend", "functions", "resources", "soak", "recipe_profile"}
)
_HEAP_ANALYSIS_OPTIONS = frozenset(
    {"workflow", "backend", "functions", "resources", "heap_analysis"}
)


class ScenarioConfig(BaseModel):
    """Scenario file settings: workflow, functions and load shaping.

    One validated form for every workflow. Fields only some workflows use carry
    defaults, and `validate_workflow` rejects the combinations the run could not
    carry out.
    """

    model_config = ConfigDict(extra="forbid")

    workflow: WorkflowName
    module_cost: ModuleCostConfig | None = Field(default=None, alias="moduleCost")
    idle_reactivation: IdleReactivationConfig | None = Field(
        default=None, alias="idleReactivation"
    )
    one_shot: OneShotConfig | None = Field(default=None, alias="oneShot")
    contract: ContractConfig | None = None
    backend: BackendName | None = None
    build: BuildStrategy = "docker"
    recipe_profile: Path | None = Field(default=None, alias="recipeProfile")
    cli_runtime: Literal["jvm", "native", "parity"] = Field(
        default="jvm", alias="cliRuntime"
    )
    functions: list[str] = Field(min_length=1)
    resources: dict[str, ResourceSpec] = Field(default_factory=dict)
    payload_profile: PayloadProfile | None = Field(
        default=None,
        alias="payloadProfile",
        validation_alias=AliasChoices("payloadProfile", "payload_profile"),
    )
    handler_envelope: bool = Field(
        default=False,
        alias="handlerEnvelope",
        validation_alias=AliasChoices("handlerEnvelope", "handler_envelope"),
    )
    async_load: bool = Field(
        default=False,
        alias="asyncLoad",
        validation_alias=AliasChoices("asyncLoad", "async_load"),
    )
    persistent_recovery: bool = Field(default=False, alias="persistentRecovery")
    retry_backoff_burst: bool = Field(default=False, alias="retryBackoffBurst")
    autoscaling: bool = False
    # The concurrency governor is not the autoscaler: it holds the replica count
    # still and moves the per-replica in-flight limit instead. Running both would
    # make a change in effective concurrency unattributable, since that value is
    # replicas x per-replica target.
    concurrency_control: bool = Field(default=False, alias="concurrencyControl")
    fixed_concurrency: int | None = Field(
        default=None, ge=1, le=8, alias="fixedConcurrency"
    )
    concurrency_total_budget: int | None = Field(
        default=None, gt=0, alias="concurrencyTotalBudget"
    )
    # Which controller the run exercises. Selectable because the question the harness
    # exists to answer is comparative: whether one mode holds latency or sheds fewer
    # requests than another is not answerable from a run of either alone.
    concurrency_mode: ConcurrencyMode = Field(
        default="ADAPTIVE_PER_POD", alias="concurrencyMode"
    )
    # `cycle` exercises the controller's trajectory; `saturation` offers more
    # than the queue can hold, which is the only condition under which a request
    # is ever rejected. Whether one controller sheds fewer than another cannot be
    # asked of a run where neither shed any.
    completion_latency: bool = Field(default=False, alias="completionLatency")
    load_profile: LoadProfile = Field(default="cycle", alias="loadProfile")
    # La composizione del carico misto. Con entrambe a zero il generatore misto e'
    # il generatore puramente sincrono, che e' come si guida un braccio di
    # confronto: uno script solo, il mix come parametri, cosi' ogni braccio e'
    # misurato dallo stesso codice.
    # A soak holds the mixed generator flat for this many minutes instead of running
    # its ramping shape. The memory question the campaign exists for needs demand that
    # never moves, so a population that grows is the system rather than the load.
    soak_minutes: int | None = Field(default=None, alias="soakMinutes", gt=0)
    # How long to keep observing after the traffic stops. It has to exceed the
    # retention windows under test, or a population still inside its own TTL would be
    # read as a leak; the plan names 30 seconds, 5 minutes and 30 minutes.
    drain_minutes: int | None = Field(default=None, alias="drainMinutes", gt=0)
    async_share: float | None = Field(default=None, alias="asyncShare", ge=0.0, le=1.0)
    idem_share: float | None = Field(default=None, alias="idemShare", ge=0.0, le=1.0)
    control_plane_runtime: ControlPlaneRuntime = Field(
        default="jvm", alias="controlPlaneRuntime"
    )
    autoscaling_strategy: AutoscalingStrategy = Field(
        default="INTERNAL", alias="autoscalingStrategy"
    )
    hpa_scale_to_zero: bool = Field(default=False, alias="hpaScaleToZero")
    # Which control-plane build this run measures. A plain string rather than a
    # Literal: the catalogue of builds lives with the code that compiles them, and
    # importing it here would make the scenario schema depend on the image layer.
    # The name is checked against that catalogue by the plan, which can also say
    # what the alternatives are.
    # An explicit image, for the comparison a variant key cannot express: two builds of
    # DIFFERENT revisions. A variant names a way of building one source, so tagging a
    # second revision with a variant key would label it as something it is not.
    # Function images to use as they are, instead of building them from this checkout.
    # An earlier version of this file did without: while every arm built its own
    # functions, naming them changed nothing. A natively compiled function is the case
    # that needs it — building would produce a JVM image from source under the same tag,
    # which is the one thing such an arm is not measuring.
    function_images: dict[str, str] = Field(
        default_factory=dict, alias="functionImages"
    )
    # The comparison profile also pins them to
    # the tags the prepare phase produces and skips their build, so every arm reuses
    # one set of function images — which a revision comparison depends on, since the
    # function SDKs are compiled into them.
    control_plane_image: str | None = Field(default=None, alias="controlPlaneImage")
    control_plane_variant: str | None = Field(default=None, alias="controlPlaneVariant")
    # The CPU budget of the control plane under test. Unset means the chart's
    # own default, which is 1 CPU: every comparison so far ran against that
    # without saying so, and `process_cpu_usage` sat at 1.00 in all fourteen
    # cells - the process pinned to the whole of the single core it was allowed.
    # Multiplies every stage of the comparison profile. 1.0 is the shape every
    # matrix so far has used; the CPU model of 2026-08-23 puts the control
    # plane's own ceiling near 5.7x and the concurrency limit near 4.2x, so the
    # interesting range starts well above the increments intuition suggests.
    load_scale: float = Field(default=1.0, alias="loadScale", gt=0)
    # The VU pool, declared rather than derived. A VU is held for a whole
    # iteration, so the pool a run needs is its rate times its latency - and past
    # the knee that latency is what the run is trying to find out. Deriving it
    # from a latency budget censored the 2x and 3x arms of 2026-08-23 at 98% and
    # 100% of their pool, which makes "VUs used" a floor rather than a demand.
    load_vus: int | None = Field(default=None, alias="loadVus", gt=0)
    load_seconds: int | None = Field(
        default=None, alias="loadSeconds", ge=30, strict=True
    )
    release: ReleaseConfig | None = None
    soak: SoakConfig | None = None
    heap_analysis: HeapAnalysisConfig | None = Field(default=None, alias="heapAnalysis")
    experiment_01: Experiment01Protocol | None = Field(
        default=None, alias="experiment01"
    )
    experiment_02: Experiment02Protocol | None = Field(
        default=None, alias="experiment02"
    )

    offload_experiment: OffloadExperimentConfig | None = Field(
        default=None, alias="offloadExperiment"
    )

    @model_validator(mode="after")
    def validate_workflow(self) -> ScenarioConfig:
        """Reject a scenario whose options do not fit its workflow.

        The one-shot, contract, soak and heap-analysis workflows are
        self-contained: each reads its own block and a fixed set of options.
        The others are checked against the load-test options they support:
        the backend, the autoscaler, the concurrency governor and the load
        profile. Returns the instance unchanged once every rule holds.
        """
        if (self.load_profile == "custom") != (self.load_seconds is not None):
            raise ValueError("loadSeconds is required only for loadProfile custom")
        if self.load_profile in {"quick", "standard", "stress", "custom"} and (
            self.workflow != "loadtest"
            or len(self.functions) != 1
            or self.autoscaling
            or self.concurrency_control
            or self.load_scale != 1
            or self.soak_minutes is not None
        ):
            raise ValueError(
                "A staged benchmark requires a single-function loadtest "
                "without scaling or a concurrency controller"
            )
        if self.offload_experiment is not None:
            self._validate_offload_experiment()
            return self
        if self.workflow == "module-cost":
            allowed = {"workflow", "backend", "build", "functions", "module_cost"}
            if (
                self.module_cost is None
                or self.backend != "k8s"
                or self.build != "docker"
                or self.functions != ["word-stats-java"]
                or self.model_fields_set - allowed
            ):
                raise ValueError("module-cost requires its fixed Kubernetes protocol")
            return self
        if self.module_cost is not None:
            raise ValueError("moduleCost requires workflow module-cost")
        if self.workflow == "idle-reactivation":
            self._validate_idle_reactivation()
            return self
        if self.idle_reactivation is not None:
            raise ValueError("idleReactivation requires workflow idle-reactivation")
        if self.workflow.startswith("one-shot-"):
            self._validate_one_shot()
            return self
        if self.one_shot is not None:
            raise ValueError("oneShot settings require a one-shot workflow")
        if self.workflow == "contract":
            self._validate_contract()
            return self
        if self.contract is not None:
            raise ValueError("contract settings require workflow contract")
        self._validate_cli_runtime_and_recipe()
        if self.workflow == "soak":
            self._validate_soak()
            return self
        if self.workflow == "heap-analysis":
            self._validate_heap_analysis()
            return self
        if self.heap_analysis is not None:
            raise ValueError(
                "heapAnalysis block belongs only to the heap-analysis workflow"
            )
        if self.soak is not None:
            raise ValueError("soak protocol belongs only to the soak workflow")
        self._validate_workload_options()
        self._validate_load_profile()
        self._validate_platform_options()
        return self

    def _unconsumed(self, consumed: frozenset[str]) -> set[str]:
        return self.model_fields_set - consumed

    def _validate_offload_experiment(self) -> None:
        allowed = frozenset(
            {
                "workflow",
                "backend",
                "build",
                "functions",
                "resources",
                "offload_experiment",
            }
        )
        if extra := self._unconsumed(allowed):
            raise ValueError(
                "offloadExperiment does not consume " + self._option_list(extra)
            )
        if (
            self.workflow != "offload-loadtest"
            or self.backend != "k8s"
            or self.build != "docker"
            or self.functions != ["word-stats-java"]
        ):
            raise ValueError(
                "offloadExperiment requires offload-loadtest, Kubernetes/docker "
                "and word-stats-java"
            )
        for name in ("control-plane", "word-stats-java"):
            spec = self.resources.get(name)
            if (
                spec is None
                or spec.requests is None
                or spec.limits is None
                or spec.requests.cpu is None
                or spec.requests.memory_mib is None
                or spec.limits.cpu is None
                or spec.limits.memory_mib is None
                or spec.limits.memory_mib < 64
            ):
                raise ValueError(
                    "offloadExperiment requires explicit CPU/RAM budgets "
                    "(at least 64 MiB)"
                )
        if set(self.resources) != {"control-plane", "word-stats-java"}:
            raise ValueError("offloadExperiment resources must match its components")

    def _validate_idle_reactivation(self) -> None:
        allowed = frozenset(
            {
                "workflow",
                "backend",
                "build",
                "functions",
                "resources",
                "idle_reactivation",
            }
        )
        if extra := self._unconsumed(allowed):
            raise ValueError(
                "idle-reactivation does not consume " + self._option_list(extra)
            )
        functions = {
            f"word-stats-{r}" for r in ("java", "go", "javascript", "python", "rust")
        }
        if (
            self.idle_reactivation is None
            or self.backend != "k8s"
            or self.build != "docker"
            or len(self.functions) != 1
            or self.functions[0] not in functions
        ):
            raise ValueError(
                "idle-reactivation requires Kubernetes, docker, "
                "one B5 function and idleReactivation"
            )
        expected = {
            "control-plane": {
                "requests": {"cpu": 0.25, "memoryMiB": 512},
                "limits": {"cpu": 2, "memoryMiB": 2048},
            },
            self.functions[0]: {
                "requests": {"cpu": 1, "memoryMiB": 256},
                "limits": {"cpu": 2, "memoryMiB": 512},
            },
        }
        actual = {
            name: spec.model_dump(by_alias=True, exclude_none=True)
            for name, spec in self.resources.items()
        }
        if actual != expected:
            raise ValueError(
                "idle-reactivation requires the matched B5 CPU/memory budgets"
            )

    @classmethod
    def _option_list(cls, names: set[str]) -> str:
        """Name options the way a scenario file spells them: `oneShot`."""
        return ", ".join(sorted(cls.model_fields[name].alias or name for name in names))

    def _undeclared_resources(self) -> set[str]:
        return set(self.resources) - set(self.functions) - {CONTROL_PLANE_RESOURCES}

    def _sets_legacy_load_options(self) -> bool:
        """Whether an option a protocol-driven load profile replaces is set."""
        return bool(
            self.concurrency_control
            or self.autoscaling
            or self.payload_profile is not None
            or self.load_vus is not None
            or self.load_scale != 1.0
            or self.drain_minutes is not None
            or self.soak_minutes is not None
        )

    def _require_resources_within(
        self,
        roles: Mapping[str, RolePolicy],
        *,
        owner: str,
        limits_message: str,
        requests_message: str,
    ) -> None:
        """Require every resource override to agree with its role's policy."""
        for name, resource in self.resources.items():
            role = roles.get(name)
            if role is None:
                raise ValueError(f"resources must refer to a declared {owner} role")
            limits = resource.limits
            if limits is not None and (
                (limits.cpu is not None and limits.cpu != role.expected_cpu)
                or (
                    limits.memory_mib is not None
                    and limits.memory_mib * _MIB != role.memory_limit_bytes
                )
            ):
                raise ValueError(limits_message)
            requests = resource.requests
            if requests is not None and (
                (requests.cpu is not None and requests.cpu > role.expected_cpu)
                or (
                    requests.memory_mib is not None
                    and requests.memory_mib * _MIB > role.memory_limit_bytes
                )
            ):
                raise ValueError(requests_message)

    def _validate_one_shot(self) -> None:
        if self.one_shot is None or self.backend != "container":
            raise ValueError("one-shot requires container backend and oneShot settings")
        if self.control_plane_image is not None or self.function_images:
            raise ValueError(
                "one-shot does not support controlPlaneImage or functionImages "
                "overrides; select images through recipeProfile and the runtime "
                "distribution"
            )
        unexpected = self._unconsumed(_ONE_SHOT_OPTIONS)
        if unexpected:
            raise ValueError(
                "one-shot does not consume these scenario options: "
                + self._option_list(unexpected)
            )
        if set(self.functions) != set(self.one_shot.functions):
            raise ValueError("oneShot functions must match the scenario")
        if self.workflow != "one-shot-calibration" and self.one_shot.profile is None:
            raise ValueError("one-shot qualification/experiment requires a profile")
        if (
            self.workflow == "one-shot-experiment"
            and self.one_shot.qualification is None
        ):
            raise ValueError("one-shot experiment requires timing qualification")

    def _validate_contract(self) -> None:
        if self.backend != "container" or self.contract is None:
            raise ValueError(
                "contract requires container backend and contract settings"
            )
        unexpected = self._unconsumed(_CONTRACT_OPTIONS)
        if unexpected:
            raise ValueError(
                "contract does not consume these scenario options: "
                + self._option_list(unexpected)
            )
        if self.build != "docker":
            raise ValueError("contract requires build: docker")

    def _validate_cli_runtime_and_recipe(self) -> None:
        if self.cli_runtime != "jvm" and self.workflow != "cli":
            raise ValueError("cliRuntime native/parity requires workflow cli")
        if self.cli_runtime != "jvm" and (
            self.recipe_profile is None or self.backend != "k8s"
        ):
            raise ValueError(
                "cliRuntime native/parity requires a local k8s recipeProfile"
            )
        if self.workflow == "validate" and self.control_plane_runtime == "native":
            raise ValueError(
                "validate native requires the recipe scenario "
                "deployment-lifecycle-k8s-native.yaml"
            )
        if self.recipe_profile is None:
            return
        if (
            not self._recipe_backend_supported()
            or self.build != "docker"
            or self.control_plane_image is not None
            or self.control_plane_variant is not None
            or self.function_images
            or self.control_plane_runtime != "jvm"
            or self.retry_backoff_burst
            or (
                self.backend == "k8s"
                and (self.handler_envelope or self.persistent_recovery)
            )
        ):
            raise ValueError(
                "recipeProfile is incompatible with these scenario options"
            )
        if not self.recipe_profile.is_absolute():
            raise ValueError("recipeProfile must be an absolute resolved path")
        if not self.recipe_profile.is_file():
            raise ValueError(f"recipeProfile does not exist: {self.recipe_profile}")

    def _recipe_backend_supported(self) -> bool:
        """Whether a recipe profile can build this workflow on this backend."""
        if self.workflow == "validate":
            return self.backend in {"container", "containerd", "k8s"}
        if self.workflow == "loadtest":
            return self.backend == "container"
        if self.workflow == "cli":
            return self.backend == "k8s"
        return (
            self.workflow == "soak"
            and self.backend == "container"
            and self.soak is not None
            and self.soak.purpose in {"smoke", "p24"}
            and all(
                role.runtime in {"jvm", "node"} for role in self.soak.roles.values()
            )
        )

    def _validate_soak(self) -> None:
        if self.soak is None:
            raise ValueError("soak workflow requires its protocol block")
        if self.backend not in {"container", "containerd"}:
            raise ValueError("soak requires a container or containerd backend")
        unexpected = self._unconsumed(_SOAK_OPTIONS)
        if unexpected:
            raise ValueError(
                "soak does not consume legacy workload options: "
                + self._option_list(unexpected)
            )
        self.soak.validate_functions(self.functions)
        for name in self.soak.roles:
            image = self.soak.images[name]
            if self.backend == "containerd":
                expected = "process" if name == "control-plane" else "oci-image"
                if image.artifact_kind != expected:
                    raise ValueError(f"{name} requires {expected} artifact")
                role = self.soak.roles[name]
                if (
                    "docker-engine" in role.collection_sources
                    or "docker-engine" in role.required_capabilities
                ):
                    raise ValueError(
                        "containerd soak cannot claim Docker engine observations"
                    )
            elif image.artifact_kind != "oci-image":
                raise ValueError("Docker soak requires OCI images for every role")
        if self._undeclared_resources():
            raise ValueError(
                "resources must refer to selected functions or control-plane"
            )
        self._require_resources_within(
            self.soak.roles,
            owner="soak",
            limits_message="resource limits disagree with the soak role policy",
            requests_message="resource requests exceed the soak role limits",
        )

    def _validate_heap_analysis(self) -> None:
        if self.heap_analysis is None:
            raise ValueError("heap-analysis workflow requires its heapAnalysis block")
        if self.backend != "container":
            raise ValueError("heap-analysis currently requires the container backend")
        unexpected = self._unconsumed(_HEAP_ANALYSIS_OPTIONS)
        if unexpected:
            raise ValueError(
                "heap-analysis does not consume legacy workload options: "
                + self._option_list(unexpected)
            )
        if self._undeclared_resources():
            raise ValueError(
                "resources must refer to selected functions or control-plane"
            )
        # The same coherence soak enforces: an incoherent scenario must fail
        # `inspect`/`plan`, not twenty minutes into a live run.
        if set(self.functions) != set(self.heap_analysis.workload.rates):
            raise ValueError("workload rates must cover exactly the selected functions")
        self._require_resources_within(
            self.heap_analysis.roles,
            owner="heap-analysis",
            limits_message="resource limits disagree with the heap-analysis role",
            requests_message="resource requests exceed the heap-analysis role limits",
        )

    def _validate_workload_options(self) -> None:
        if self.workflow in ("validate", "cli") and self.backend is None:
            raise ValueError(f"backend is required for {self.workflow} workflow")
        if self.retry_backoff_burst and (
            self.workflow != "validate"
            or self.backend != "k8s"
            or self.functions != ["word-stats-java"]
        ):
            raise ValueError(
                "retry backoff burst requires validate k8s with word-stats-java"
            )
        if self.workflow == "offload" and self.backend is not None:
            raise ValueError("offload workflow does not take a backend")
        if self._undeclared_resources():
            raise ValueError(
                "resources must refer to selected functions, or to "
                f"{CONTROL_PLANE_RESOURCES!r}"
            )
        if self.autoscaling and self.workflow != "loadtest":
            raise ValueError("autoscaling is only supported by the loadtest workflow")
        if self.concurrency_control and self.workflow != "loadtest":
            raise ValueError(
                "concurrencyControl is only supported by the loadtest workflow"
            )
        if self.concurrency_mode != "ADAPTIVE_PER_POD" and not self.concurrency_control:
            raise ValueError("concurrencyMode requires concurrencyControl=true")
        if (self.concurrency_mode == "FIXED") != (self.fixed_concurrency is not None):
            raise ValueError(
                "fixedConcurrency is required only for concurrencyMode=FIXED"
            )
        if self.concurrency_total_budget is not None and not self.concurrency_control:
            raise ValueError("concurrencyTotalBudget requires concurrencyControl=true")
        if self.concurrency_control and self.autoscaling:
            raise ValueError("concurrencyControl cannot run together with autoscaling")

    def _validate_load_profile(self) -> None:
        if self.load_profile == "function-runtime":
            allowed = {
                f"word-stats-{runtime}"
                for runtime in ("java", "go", "javascript", "python", "rust")
            }
            if (
                self.workflow != "loadtest"
                or self.backend != "k8s"
                or len(self.functions) != 1
                or self.functions[0] not in allowed
                or self.concurrency_control
                or self.autoscaling
                or self.control_plane_runtime != "jvm"
                or self.payload_profile != "medium"
                or self.control_plane_image
                or self.function_images
                or self.recipe_profile
            ):
                raise ValueError(
                    "function-runtime requires one word-stats runtime, Kubernetes JVM, "
                    "medium payloads and fixed scheduling"
                )
            for key in ("control-plane", self.functions[0]):
                value = self.resources.get(key)
                if (
                    value is None
                    or value.requests is None
                    or value.limits is None
                    or any(
                        getattr(section, field) is None
                        for section in (value.requests, value.limits)
                        for field in ("cpu", "memory_mib")
                    )
                ):
                    raise ValueError(
                        "function-runtime requires explicit CPU/memory "
                        "requests and limits"
                    )
        if self.load_profile != "mixed" and (
            self.async_share is not None or self.idem_share is not None
        ):
            raise ValueError("asyncShare and idemShare belong to loadProfile: mixed")
        if (self.async_share or 0.0) + (self.idem_share or 0.0) > 1.0:
            raise ValueError("asyncShare + idemShare cannot exceed 1.0")
        if (self.load_profile == "experiment-02") != (self.experiment_02 is not None):
            raise ValueError(
                "the experiment02 block belongs to loadProfile: experiment-02, "
                "which requires it"
            )
        if self.load_profile == "experiment-02":
            self._validate_experiment_02()
        if (self.load_profile == "experiment-01") != (self.experiment_01 is not None):
            raise ValueError(
                "the experiment01 block belongs to loadProfile: experiment-01, "
                "which requires it"
            )
        if self.load_profile == "experiment-01":
            self._validate_experiment_01()
        elif self.load_profile in ("comparison", "mixed"):
            # The script drives a named pair, and holds the functions fixed so the
            # control-plane build is the only thing that varies between runs.
            if len(self.functions) != 2:
                raise ValueError("the comparison profile drives exactly two functions")
            if self.concurrency_control or self.autoscaling:
                raise ValueError(
                    "the comparison profile compares control-plane builds; a governor "
                    "or an autoscaler would move the limits underneath that comparison"
                )
        if (
            self.load_profile not in ("comparison", "mixed", "experiment-01")
            and self.control_plane_variant is not None
        ):
            raise ValueError(
                "controlPlaneVariant selects one of the builds the comparison profile "
                "compares; no other profile builds them"
            )

    def _validate_experiment_02(self) -> None:
        if (
            self.workflow != "loadtest"
            or self.backend != "container"
            or self.functions != [EXPERIMENT_02_FUNCTION]
            or self.experiment_01 is not None
        ):
            raise ValueError(
                "experiment-02 is a container loadtest of qr-code-rust alone"
            )
        if self._sets_legacy_load_options():
            raise ValueError(
                "experiment-02 takes its load from the experiment02 block; "
                "governors, autoscaling and legacy load options do not apply"
            )

    def _validate_experiment_01(self) -> None:
        if (
            self.workflow != "loadtest"
            or self.backend != "k8s"
            or self.functions != [EXPERIMENT_01_FUNCTION]
        ):
            raise ValueError(
                "experiment-01 is a Kubernetes loadtest of qr-code-rust alone"
            )
        if self._sets_legacy_load_options():
            raise ValueError(
                "experiment-01 takes its load from the experiment01 block; "
                "governors, autoscaling and legacy load options do not apply"
            )
        for name in (CONTROL_PLANE_RESOURCES, EXPERIMENT_01_FUNCTION):
            spec = self.resources.get(name)
            if (
                spec is None
                or spec.requests is None
                or spec.limits is None
                or None
                in (
                    spec.requests.cpu,
                    spec.requests.memory_mib,
                    spec.limits.cpu,
                    spec.limits.memory_mib,
                )
            ):
                raise ValueError(
                    "experiment-01 declares explicit CPU and memory requests "
                    f"and limits for {name}"
                )

    def _validate_platform_options(self) -> None:
        if self.autoscaling_strategy == "HPA" and not self.autoscaling:
            raise ValueError("HPA autoscaling requires autoscaling=true")
        if self.autoscaling_strategy == "HPA" and self.backend != "k8s":
            raise ValueError("HPA autoscaling requires the k8s backend")
        if self.hpa_scale_to_zero and self.autoscaling_strategy != "HPA":
            raise ValueError("HPA scale-to-zero requires autoscalingStrategy=HPA")
        if self.async_load and (
            self.workflow != "validate"
            or self.backend not in ("container", "containerd")
        ):
            raise ValueError(
                "async load requires the validate workflow with a container backend"
            )
        if self.persistent_recovery and self.workflow != "validate":
            raise ValueError(
                "persistentRecovery is only supported by the validate workflow"
            )
        if self.workflow == "release" and self.release is None:
            raise ValueError("release workflow requires a 'release' config block")
