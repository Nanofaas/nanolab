"""Helm values and the operation that deploys the control plane with them."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from nanolab.core.deployment import (
    CONTROL_PLANE_NODE_PORT,
    PROMETHEUS_NODE_PORT,
)


def _image_parts(image: str) -> tuple[str, str]:
    repository, separator, tag = image.rpartition(":")
    if not separator:
        return image, "latest"
    return repository, tag


def control_plane_helm_values(  # NOSONAR (S3776): the flat key map needs conditionals
    *,
    namespace: str,
    control_plane_image: str | None,
    image_pull_policy: str = "Always",
    expose_node_port: bool = False,
    metrics_profile: str | None = None,
    sync_queue_admission_enabled: bool = False,
    sync_queue_max_depth: int | None = None,
    container_metrics: bool = False,
    admin_runtime_config: bool = False,
    control_plane_resources: Mapping[str, Mapping[str, float | int | str]]
    | None = None,
) -> dict[str, str]:
    """Turn a scenario's control-plane settings into the chart's `--set` values.

    `None` and `False` mean "leave the chart default alone", so only the keys
    the scenario actually asked about end up in the returned map.
    """
    callback_url = (
        f"http://control-plane.{namespace}"  # NOSONAR (S5332): in-cluster service DNS
        ".svc.cluster.local:8080/v1/internal/executions"
    )
    values = {
        "namespace.create": "false",
        "namespace.name": namespace,
        "controlPlane.image.pullPolicy": image_pull_policy,
        "demos.enabled": "false",
        "prometheus.create": "false",
    }
    if control_plane_image is not None:
        repository, tag = _image_parts(control_plane_image)
        values["controlPlane.image.repository"] = repository
        values["controlPlane.image.tag"] = tag
    if sync_queue_max_depth is not None:
        sync_queue_depth_value = sync_queue_max_depth
    elif expose_node_port:
        sync_queue_depth_value = 100
    else:
        sync_queue_depth_value = 1
    sync_queue_depth = str(sync_queue_depth_value)
    sync_queue_wait = "30s" if expose_node_port else "5s"
    extra_env = [
        ("NANOFAAS_DEPLOYMENT_DEFAULT_BACKEND", "k8s"),
        ("NANOFAAS_K8S_CALLBACK_URL", callback_url),
        # SyncQueueProperties is bound to the bare `sync-queue` prefix, so these
        # carry no `NANOFAAS_`. Two that did were removed: nothing in the platform
        # declares a `nanofaas.sync-queue` prefix, so they set nothing —
        # NANOFAAS_SYNC_QUEUE_ENABLED silently duplicated the line above it, and
        # NANOFAAS_SYNC_QUEUE_MAX_CONCURRENCY named a property that does not exist
        # on the record at all. Reading a load test's results, the second one cost
        # an hour: a run was blamed on a sync queue throttled to one in flight, a
        # setting nothing had ever applied.
        ("SYNC_QUEUE_ENABLED", "true"),
        ("SYNC_QUEUE_ADMISSION_ENABLED", str(sync_queue_admission_enabled).lower()),
        ("SYNC_QUEUE_MAX_DEPTH", sync_queue_depth),
        ("SYNC_QUEUE_MAX_ESTIMATED_WAIT", "2s"),
        ("SYNC_QUEUE_MAX_QUEUE_WAIT", sync_queue_wait),
        ("SYNC_QUEUE_RETRY_AFTER_SECONDS", "2"),
        ("SYNC_QUEUE_THROUGHPUT_WINDOW", "10s"),
        ("SYNC_QUEUE_PER_FUNCTION_MIN_SAMPLES", "1"),
    ]
    if metrics_profile is not None:
        extra_env.append(("NANOFAAS_METRICS_PROFILE", metrics_profile))
    if metrics_profile == "advanced":
        # It shows the CPU and memory of functions, read from the kubelets.
        values["rbac.nodeMetrics"] = "true"
    if admin_runtime_config:
        # Relaxed binding for `nanofaas.admin.runtime-config.enabled`: the hyphen
        # disappears in the environment-variable form, so RUNTIMECONFIG is one word.
        # Off unless asked: it is an unauthenticated admin API, and only the `cli`
        # workflow reads it.
        extra_env.append(("NANOFAAS_ADMIN_RUNTIMECONFIG_ENABLED", "true"))
    _set_extra_env(values, extra_env)
    if expose_node_port:
        from nanolab.tasks.loadtest.two_vm import (
            TWO_VM_CONTROL_PLANE_ACTUATOR_NODE_PORT,
        )

        values["controlPlane.service.type"] = "NodePort"
        values["controlPlane.service.nodePorts.http"] = str(CONTROL_PLANE_NODE_PORT)
        values["controlPlane.service.nodePorts.actuator"] = str(
            TWO_VM_CONTROL_PLANE_ACTUATOR_NODE_PORT
        )
        values["prometheus.create"] = "true"
        values["prometheus.service.type"] = "NodePort"
        values["prometheus.service.nodePort"] = str(PROMETHEUS_NODE_PORT)
    # Il chart mette 1 CPU di default, e un load test lo eredita in silenzio: un
    # run che non dichiara la risorsa piu' scarsa della cosa che misura lascia
    # decidere il risultato a un default di packaging. Qui i limiti arrivano
    # dallo scenario, CPU e memoria insieme - un solo modo di dirlo, perche' due
    # prima o poi si contraddicono.
    if control_plane_resources:
        # requests e limits arrivano nella forma dello schema di scenario
        # ({"limits": {"cpu": 2, "memoryMiB": 1024}}); il chart li vuole come
        # quantita Kubernetes, e senza la conversione un `2` finirebbe nel
        # manifest come due millicore.
        for section, quantities in control_plane_resources.items():
            for name, value in (quantities or {}).items():
                if name == "cpu":
                    rendered = (
                        f"{value:g}" if isinstance(value, (int, float)) else str(value)
                    )
                elif name in ("memoryMiB", "memory_mib"):
                    name, rendered = "memory", f"{int(value)}Mi"
                else:
                    continue
                values[f"controlPlane.resources.{section}.{name}"] = rendered
    if container_metrics:
        # What every container cost in memory and CPU, which nothing else records:
        # Prometheus scrapes the control plane's own actuator, so the functions'
        # footprint is absent from a run record, and the control plane reports only
        # its JVM heap — a number a natively compiled build does not publish at all.
        # The chart already carries the scrape job and the RBAC for it.
        #
        # Off by default rather than on for every load test: it adds a kubelet
        # scrape and the RBAC to reach it, and turning that on underneath runs that
        # never asked for it would change what they deploy in order to serve a
        # different experiment. Ask for it where it is read.
        values["prometheus.containerMetrics.enabled"] = "true"
        values["prometheus.containerMetrics.mode"] = "kubelet"
    return values


def _set_extra_env(
    values: dict[str, str], extra_env: Iterable[tuple[str, str]]
) -> None:
    for index, (name, value) in enumerate(extra_env):
        values[f"controlPlane.extraEnv[{index}].name"] = name
        values[f"controlPlane.extraEnv[{index}].value"] = value


def helm_set_args(values: Mapping[str, str]) -> tuple[str, ...]:
    """Turn a value map into Helm's `--set key=value` arguments.

    Public and shared: four plan builders need it, and the private copies they
    each kept had to be corrected in three places at once.
    """
    args: list[str] = []
    for key, value in values.items():
        args.extend(["--set", f"{key}={value}"])
    return tuple(args)


def rust_comparison_helm_values(
    args: tuple[str, ...], modules: tuple[str, ...]
) -> tuple[str, ...]:
    """Keep the prepared image and use the selected Rust composition in Helm."""
    image: list[str] = []
    settings: list[str] = []
    for flag, assignment in zip(args[::2], args[1::2], strict=True):
        target = image if assignment.startswith("controlPlane.image.") else settings
        target.extend((flag, assignment))
    values = {"controlPlane.runtime": "rust"}
    for index, module in enumerate(modules):
        values[f"controlPlane.modules[{index}]"] = module
    return (
        *image,
        *recipe_helm_overrides(
            tuple(settings), mode="rust", sync_queue="sync-queue" in modules
        ),
        *helm_set_args(values),
    )


def recipe_helm_overrides(
    args: tuple[str, ...], *, mode: str | None, sync_queue: bool = True
) -> tuple[str, ...]:
    """Keep scenario settings separate from the verified control-plane selection."""
    protected = (
        "controlPlane.runtime",
        "controlPlane.modules",
        "controlPlane.moduleCapabilities",
        "controlPlane.image",
    )
    values: dict[str, str] = {}
    for flag, assignment in zip(args[::2], args[1::2], strict=True):
        key, separator, value = assignment.partition("=")
        if (
            flag != "--set"
            or not separator
            or "," in assignment
            or "\\" in key
            or key == "controlPlane"
            or (key.startswith(protected) and key != "controlPlane.image.pullPolicy")
        ):
            raise ValueError(f"Invalid recipe Helm override: {key}")
        values[key] = value
    if mode == "native":
        values.setdefault("controlPlane.resources.limits.cpu", "1")
        values["controlPlane.jvm.ioWorkerCount"] = ""
    if mode == "rust":
        # Rust selects Kubernetes at build time and retired callback URLs.
        env = {"NANOFAAS_K8S_IMAGEPULLPOLICY": "IfNotPresent"}
        for key in list(values):
            if not key.startswith("controlPlane.extraEnv[") or not key.endswith(
                ".name"
            ):
                continue
            name = values.pop(key)
            value = values.pop(key.removesuffix(".name") + ".value")
            if name in {
                "NANOFAAS_DEPLOYMENT_DEFAULT_BACKEND",
                "NANOFAAS_K8S_CALLBACK_URL",
            }:
                continue
            if name.startswith("SYNC_QUEUE_"):
                if not sync_queue:
                    continue
                name = "SYNCQUEUE_" + name.removeprefix("SYNC_QUEUE_").replace("_", "")
            env[name] = value
        _set_extra_env(values, env.items())
    return helm_set_args(values)
