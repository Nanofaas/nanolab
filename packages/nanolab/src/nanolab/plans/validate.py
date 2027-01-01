"""Build the `validate` workflow: one smoke run of the platform per backend.

The scenario's selected functions are resolved into Sonata's task shape, the
per-family envelope and async checks are derived from what the nanoFaaS
checkout ships, and each backend receives the resource graph it needs — a
compose project on `container`, the Helm release and queue probe on `k8s`.
"""

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cached_property, partial
from pathlib import Path, PurePath, PurePosixPath
from typing import Literal

import yaml
from sonata_engine import Resource, Workflow
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor

from nanolab.application.functions import (
    resolve_function,
    resolve_function_payloads,
    resolve_recipe_services,
    sonata_function,
)
from nanolab.application.vm_provider import (
    provider_for_environment,
    vm_request_for_role,
)
from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.core.deployment import LOCAL_REGISTRY
from nanolab.functions.catalog import (
    configured_functions_root,
    resolve_function_definition,
)
from nanolab.tasks.components.bootstrap import platform_chart
from nanolab.tasks.components.helm import control_plane_helm_values, helm_set_args
from nanolab.tasks.compose import (
    DockerComposeProject,
    docker_compose_resource,
    local_registry,
    platform_compose_project,
)
from nanolab.tasks.containerd_maven import (
    platform_coordinates,
    repository_for_build,
    requires_containerd_maven,
)
from nanolab.tasks.containerd_rootless import (
    control_plane_resource,
    registry_resource,
    run_for_environment,
)
from nanolab.tasks.http_function import HttpFunctionExpectation
from nanolab.tasks.kubectl import PinnedKubeconfigExecutor
from nanolab.tasks.recipes.builder import recipe_builder_resource
from nanolab.tasks.recipes.kubernetes import (
    minikube_images_resource,
    minikube_target_resource,
    recipe_namespace_resource,
)
from nanolab.tasks.recipes.multiarch import (
    is_multiarch_recipe,
    multiarch_recipe_distribution_resource,
    require_multiarch_validation_profile,
)
from nanolab.tasks.recipes.profile import read_profile as _read_profile
from nanolab.tasks.recipes.remote import (
    remote_recipe_distribution_resource,
    remote_recipe_root,
    remote_recipe_run_resource,
)
from nanolab.tasks.recipes.validation import (
    recipe_compose_resource,
    recipe_watchdog_resource,
)
from nanolab.tasks.recipes.workflow import (
    RecipeBinding,
    assembled_recipe_distribution_resource,
    recipe_distribution_resource,
    recipe_run_resource,
    require_object,
)
from nanolab.tasks.validation.recovery import managed_container_cleanup_resource
from nanolab.tasks.validation.workflow import (
    AsyncCheck,
    EnvelopeCheck,
    ValidateWorkflowRequest,
    build_validate_workflow,
)
from nanolab.tasks.validation.workflow import ValidateFunction as SonataFunction
from nanolab.workspace.paths import (
    bundled_assets_root,
    operator_workspace_root,
    platform_root,
)
from nanolab.workspace.provenance import source_fingerprint
from nanolab.workspace.recipe import require_recipe_v3
from nanolab.workspace.source import git_state

_QUEUE_NAME = "k8s-sync-queue"
_QUEUE_SERVICE = ("warm-echo", "java")
_KUBERNETES_MODULES = frozenset(
    {"k8s-deployment-provider", "build-metadata", "sync-queue"}
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_QR_CODES = (
    "qr-code-exec",
    "qr-code-go",
    "qr-code-java",
    "qr-code-javascript",
    "qr-code-python",
)
_ROMAN_NUMERALS = (
    "roman-numeral-exec",
    "roman-numeral-go",
    "roman-numeral-java",
    "roman-numeral-javascript",
    "roman-numeral-python",
)
_JSON_TRANSFORMS = (
    "json-transform-exec",
    "json-transform-go",
    "json-transform-java",
    "json-transform-javascript",
    "json-transform-python",
)
_HEADER_ENVELOPE_PROBES = (
    "handler-envelope-exec",
    "handler-envelope-go",
    "handler-envelope-java",
    "handler-envelope-javascript",
    "handler-envelope-python",
)
_BINARY_ENVELOPE_PROBE = "binary-envelope-java"
_HANDLER_ENVELOPE_TARGETS = (
    *_QR_CODES,
    *_ROMAN_NUMERALS,
    *_JSON_TRANSFORMS,
    *_HEADER_ENVELOPE_PROBES,
    _BINARY_ENVELOPE_PROBE,
    "word-stats-java",
)
_EMPTY_INPUT_PAYLOAD = '{"input":{}}'
_ASYNC_CONTROL_PLANE_MODULES = "container-deployment-provider,async-queue"


def recipe_run_tag(run_dir: Path) -> str:
    """Derive one stable, run-specific image tag from the selected evidence path."""
    return "recipe-" + hashlib.sha256(str(run_dir.resolve()).encode()).hexdigest()[:12]


def require_recipe_environment(
    config: ScenarioConfig, environment: EnvironmentConfig
) -> None:
    """Reject recipe and environment combinations before provisioning."""
    if config.recipe_profile is None:
        return
    profile = _read_profile(config.recipe_profile)
    require_recipe_v3(profile)
    if config.async_load and "async-queue" not in (
        (profile.get("controlPlane") or {}).get("modules") or ()
    ):
        raise ValueError("asyncLoad requires the async-queue module in the recipe")
    if config.workflow == "soak":
        from nanolab.tasks.soak.recipe import validate_soak_recipe

        if (
            config.backend != "container"
            or environment.provider != "local"
            or config.soak is None
        ):
            raise ValueError("Recipe soak requires a local container environment")
        validate_soak_recipe(
            config.recipe_profile,
            config.soak,
            platform=config.soak.images["control-plane"].platform,
        )
        return
    if is_multiarch_recipe(config.recipe_profile):
        if (
            config.workflow != "validate"
            or config.backend != "container"
            or environment.provider != "local"
            or config.functions != ["word-stats-java"]
        ):
            raise ValueError(
                "Multiarch recipes support local container JVM validation only"
            )
        require_multiarch_validation_profile(config.recipe_profile)
    allowed = (
        {"local"}
        if config.backend == "container"
        else {"multipass"}
        if config.backend == "containerd"
        else {"local", "multipass"}
    )
    if (
        config.backend not in {"container", "containerd", "k8s"}
        or environment.provider not in allowed
    ):
        raise ValueError(
            f"recipeProfile for {config.backend} does not support "
            f"provider {environment.provider}"
        )

    if config.workflow == "validate" and config.backend == "containerd":
        require_containerd_profile(config.recipe_profile)
    if config.workflow == "validate" and config.backend == "k8s":
        services = profile.get("services")
        if (
            not isinstance(services, list)
            or len(services) != 1
            or not isinstance(services[0], dict)
            or (services[0].get("name"), services[0].get("sdk")) != _QUEUE_SERVICE
            or not services[0].get("container")
        ):
            raise ValueError(
                "Kubernetes validation requires a warm-echo Java service image"
            )


def require_containerd_profile(path: Path) -> None:
    """Check publish destination and launcher compatibility before VM acquisition."""
    try:
        profile = _read_profile(path)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Invalid containerd profile: {exc}") from exc
    registry = require_object(profile.get("registry"), "containerd registry")
    repository = registry.get("repository")
    if not isinstance(repository, str) or not repository.startswith(
        f"{LOCAL_REGISTRY}/"
    ):
        raise ValueError("Use the VM-local registry for containerd validation")
    server = require_object(profile.get("controlPlane"), "containerd controlPlane")
    build = require_object(server.get("build"), "containerd build")
    container = require_object(server.get("container"), "containerd container")
    modules = server.get("modules")
    mode = build.get("mode")
    if (
        "platforms" in registry
        or not isinstance(container.get("image"), str)
        or not container["image"].strip()
        or mode not in ("jvm", "native", "rust")
        or not isinstance(modules, list)
        or "containerd-deployment-provider" not in modules
        or "build-metadata" not in modules
    ):
        raise ValueError(
            "Expected a single-platform JVM, native or Rust image with "
            "containerd-deployment-provider and build-metadata"
        )
    if mode == "native" and (build.get("builder") != "container" or "jvm" in server):
        raise ValueError("Native containerd validation requires the container builder")
    if mode == "rust":
        args = server.get("args")
        if (
            build != {"mode": "rust", "profile": "release"}
            or "jvm" in server
            or "config" in server
            or not isinstance(args, list)
            or not all(isinstance(arg, str) for arg in args)
            or "--listen=0.0.0.0:8080" not in args
            or "--management-listen=0.0.0.0:8081" not in args
        ):
            raise ValueError(
                "Expected a release containerd Rust server with both listeners"
            )


def _handler_envelope_checks(
    functions: dict[str, SonataFunction],
) -> tuple[EnvelopeCheck, ...]:
    missing = [key for key in _HANDLER_ENVELOPE_TARGETS if key not in functions]
    if missing:
        raise ValueError(f"handler envelope requires {', '.join(missing)}")

    def name(key: str) -> str:
        return functions[key].name

    marker = (("X-NanoFaaS-Function-Status", "true"),)
    return (
        *(
            EnvelopeCheck(
                name(key),
                '{"input":{"text":"https://example.org/invite/abc","size":256}}',
                HttpFunctionExpectation(
                    status=200,
                    api_status="success",
                    status_code=200,
                    required_headers=(
                        *marker,
                        ("Content-Type", "application/json"),
                        ("X-NanoFaaS-Encoding", "base64"),
                    ),
                    forbidden_header_values=(("Content-Type", "image/png"),),
                    api_headers={"Content-Type": "image/png"},
                    encoding="base64",
                    decoded_prefix=_PNG_SIGNATURE,
                ),
            )
            for key in _QR_CODES
        ),
        *(
            EnvelopeCheck(
                name(key),
                _EMPTY_INPUT_PAYLOAD,
                HttpFunctionExpectation(
                    status=422,
                    api_status="success",
                    output={"error": "missing required field: number"},
                    status_code=422,
                    required_headers=marker,
                ),
            )
            for key in _ROMAN_NUMERALS
        ),
        *(
            EnvelopeCheck(
                name(key),
                _EMPTY_INPUT_PAYLOAD,
                HttpFunctionExpectation(
                    status=400,
                    api_status="success",
                    output={
                        "error": (
                            "Fields 'data' (array) and 'groupBy' (string) are required"
                        )
                    },
                    status_code=400,
                    required_headers=marker,
                ),
            )
            for key in _JSON_TRANSFORMS
        ),
        *(
            EnvelopeCheck(
                name(key),
                '{"input":{"message":"body-sentinel"},"headers":{"x-e2e-token":"forged"}}',
                HttpFunctionExpectation(
                    status=200,
                    api_status="success",
                    output={"body": "body-sentinel", "header": "header-sentinel"},
                    status_code=None,
                    api_headers=None,
                    encoding=None,
                ),
                headers=("X-E2E-Token: header-sentinel",),
            )
            for key in _HEADER_ENVELOPE_PROBES
        ),
        EnvelopeCheck(
            name(_BINARY_ENVELOPE_PROBE),
            _EMPTY_INPUT_PAYLOAD,
            HttpFunctionExpectation(
                status=200,
                api_status="success",
                status_code=200,
                required_headers=(
                    *marker,
                    ("Content-Type", "application/json"),
                    ("X-NanoFaaS-Encoding", "base64"),
                ),
                forbidden_header_values=(("Content-Type", "application/octet-stream"),),
                api_headers={"Content-Type": "application/octet-stream"},
                encoding="base64",
                decoded_bytes=b"\x00\x01\x02",
            ),
        ),
        # Java Lite is deliberately exercised by its ordinary invoke only: its
        # binding was not part of the envelope changes covered by this scenario.
        EnvelopeCheck(
            name("word-stats-java"),
            functions["word-stats-java"].payload,
            HttpFunctionExpectation(
                status=200,
                api_status="success",
                status_code=None,
                api_headers=None,
                encoding=None,
                forbidden_headers=("X-NanoFaaS-Function-Status", "X-NanoFaaS-Encoding"),
            ),
        ),
    )


def _async_checks(
    functions: dict[str, SonataFunction], config: ScenarioConfig, repo_root: Path | None
) -> tuple[AsyncCheck, ...]:
    """One async check per payload file each selected function owns.

    Reads the selected catalog's payloads, wrapping each raw input in the
    `{"input": ...}` envelope the control plane expects.
    """
    checks: list[AsyncCheck] = []
    for key in config.functions:
        name = functions[key].name
        checks.extend(
            AsyncCheck(
                function_name=name,
                payload=json.dumps({"input": payload.input}, separators=(",", ":")),
                expected_output=payload.expected,
                payload_name=payload.name,
            )
            for payload in resolve_function_payloads(key, source_root=repo_root)
        )
    return tuple(checks)


def _apply_function_images(
    functions: dict[str, SonataFunction], overrides: dict[str, str]
) -> None:
    for key, image in overrides.items():
        if key not in functions:
            raise ValueError(f"functionImages contains an unselected function: {key}")
        if not image or image.startswith("-") or any(c.isspace() for c in image):
            raise ValueError(f"Invalid functionImages reference for {key}")
        functions[key] = replace(functions[key], image=image, prebuilt=True)

    prebuilt = set(overrides.values())
    for key, function in functions.items():
        if not function.prebuilt and function.image in prebuilt:
            raise ValueError(
                f"functionImages would be overwritten by the build for {key}"
            )


def _validation_functions_root(
    config: ScenarioConfig, environment: EnvironmentConfig, repo_root: Path | None
) -> Path | None:
    catalog = configured_functions_root()
    if catalog is not None:
        return catalog
    if config.recipe_profile and config.backend in {"k8s", "containerd", "container"}:
        needs_catalog = repo_root is not None and (repo_root / "bom.yaml").is_file()
        if config.backend == "containerd":
            # The historical Java service only starts a JVM from its checkout.
            build = _read_profile(config.recipe_profile)["controlPlane"]["build"]
            needs_catalog = needs_catalog or build["mode"] != "jvm"
        if needs_catalog:
            raise ValueError(
                "Set NANOFAAS_FUNCTIONS_ROOT to the functions checkout in bom.yaml"
            )
    return repo_root


def _require_pinned_catalog(platform: Path | None, catalog: Path) -> dict[str, object]:
    """Match local payloads to the functions commit used by Gradle."""
    if platform is None or not (platform / "bom.yaml").is_file():
        raise ValueError("Set NANOFAAS_ROOT to a platform checkout with bom.yaml")
    try:
        bom = _read_profile(platform / "bom.yaml")
        sources = require_object(bom.get("sources"), "bom.yaml sources")
        pin = require_object(sources.get("functions"), "bom.yaml functions")
        if not (catalog / ".git").exists():
            raise ValueError("Use a Git checkout of the functions pin from bom.yaml")
        state = git_state(catalog)
    except (OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot check functions against bom.yaml: {exc}") from exc
    if not state.clean or state.commit != pin.get("rev"):
        raise ValueError(
            "Use a clean NANOFAAS_FUNCTIONS_ROOT at bom.yaml sources.functions.rev"
        )
    return sources


def _watchdog_sdk(pins: dict[str, object]) -> Path:
    path = os.environ.get("NANOFAAS_SDKS_ROOT", "").strip()
    if not path:
        raise ValueError("Set NANOFAAS_SDKS_ROOT to verify the watchdog version")
    sdk = Path(path).resolve()
    pin = require_object(pins.get("sdks"), "bom.yaml sdks")
    state = git_state(sdk)
    if not state.clean or state.commit != pin.get("rev"):
        raise ValueError("Use a clean NANOFAAS_SDKS_ROOT at bom.yaml sources.sdks.rev")
    return sdk


def require_validation_inputs(
    config: ScenarioConfig, environment: EnvironmentConfig, repo_root: Path | None
) -> tuple[Path | None, dict[str, object] | None]:
    """Resolve payloads and capture platform pins before provisioning the stack."""
    require_recipe_environment(config, environment)
    if config.workflow != "validate":
        return repo_root, None
    root = _validation_functions_root(config, environment, repo_root)
    if "NANOFAAS_FUNCTIONS_ROOT" not in os.environ or root is None:
        return root, None
    pins = None
    if config.recipe_profile is not None:
        repo_root = platform_root(repo_root)
        pins = _require_pinned_catalog(repo_root, root)
        if requires_containerd_maven(config) and repo_root is not None:
            platform_coordinates(repo_root)
    for key in config.functions:
        resolve_function_definition(key, root)
    return root, pins


@dataclass(frozen=True)
class _Selection:
    """What every backend graph is built from, resolved before any resource."""

    config: ScenarioConfig
    environment: EnvironmentConfig
    bindings: RoleBindings
    root: Path
    functions_root: Path | None
    platform_sources: dict[str, object] | None
    functions: dict[str, SonataFunction]
    watchdog_root: Path | None
    # The recipe's warm Java services by name, and those run beside the platform.
    services: dict[str, SonataFunction]
    standalone_services: tuple[str, ...]
    requested_run_dir: Path | None

    @property
    def executor(self) -> RoleBoundCommandTaskExecutor:
        return RoleBoundCommandTaskExecutor(self.bindings)

    @property
    def run_dir(self) -> Path:
        return (
            self.requested_run_dir or operator_workspace_root() / "runs/recipe-preview"
        )

    @cached_property
    def components(self) -> dict[str, tuple[str, str]]:
        """The recipe component, family and SDK, behind each selected function."""
        definitions = {
            key: resolve_function_definition(key, self.functions_root)
            for key in self.config.functions
        }
        return {
            self.functions[key].name: (definition.family, definition.runtime)
            for key, definition in definitions.items()
        }

    @property
    def selected(self) -> tuple[tuple[str, str], ...]:
        return tuple(self.components.values())


@dataclass(frozen=True)
class _RecipeCluster:
    """A recipe's images where a cluster can pull them, and how to reach both."""

    bindings: RoleBindings
    role: Literal["host", "stack"]
    distribution: Resource
    published: Resource
    chart: PurePath
    target: Resource | None = None
    kubeconfig: Path | None = None
    remote_root: PurePosixPath | None = None


@dataclass(frozen=True)
class _Graph:
    """One backend's request with the resources its workflow holds."""

    request: ValidateWorkflowRequest
    bindings: RoleBindings
    requires: tuple[Resource, ...] = ()
    control_plane_process: Callable[[], Resource] | None = None


def _select(
    config: ScenarioConfig,
    bindings: RoleBindings,
    repo_root: Path | None,
    tool_root: Path | None,
    environment: EnvironmentConfig,
    run_dir: Path | None,
) -> _Selection:
    """Resolve the functions, services and pins, refusing what cannot run."""
    root = repo_root or Path.cwd()
    functions_root, platform_sources = require_validation_inputs(
        config, environment, repo_root
    )
    if platform_sources is not None:
        root = platform_root(root) or root
    if config.backend != "k8s" and "control-plane" in config.resources:
        # Only the Helm chart takes them; accepting them here would report a
        # validation of limits the platform never ran under.
        raise ValueError(
            f"{config.backend} validation cannot apply control-plane resources"
        )
    functions = {
        key: sonata_function(
            resolve_function(
                config, key, source_root=functions_root, tool_root=tool_root
            )
        )
        for key in config.functions
    }
    if config.function_images:
        if config.backend != "container" or environment.provider != "local":
            raise ValueError("functionImages requires local container validation")
        _apply_function_images(functions, config.function_images)
    watchdog_root = None
    services: dict[str, SonataFunction] = {}
    standalone_services: tuple[str, ...] = ()
    if config.backend == "container" and config.recipe_profile is not None:
        if platform_sources is not None and any(
            service.get("name") == "watchdog"
            for service in _read_profile(config.recipe_profile).get("services", [])
        ):
            watchdog_root = _watchdog_sdk(platform_sources)
        services, standalone_services = resolve_recipe_services(
            config.recipe_profile,
            source_root=functions_root or root,
            tool_root=tool_root,
            sdk_root=watchdog_root,
        )
    if {service.name for service in services.values()} & {
        function.name for function in functions.values()
    }:
        raise ValueError(
            "Recipe service registration conflicts with a selected function"
        )
    return _Selection(
        config=config,
        environment=environment,
        bindings=bindings,
        root=root,
        functions_root=functions_root,
        platform_sources=platform_sources,
        functions=functions,
        watchdog_root=watchdog_root,
        services=services,
        standalone_services=standalone_services,
        requested_run_dir=run_dir,
    )


def _service_envelope_checks(
    services: dict[str, SonataFunction],
) -> tuple[EnvelopeCheck, ...]:
    """Require the warm service, when the recipe has one, to echo its input."""
    service = services.get("warm-echo")
    if service is None:
        return ()
    return (
        EnvelopeCheck(
            service.name,
            service.payload,
            HttpFunctionExpectation(
                status=200,
                api_status="success",
                output=json.loads(service.payload)["input"],
            ),
        ),
    )


def build_validate_plan(
    config: ScenarioConfig,
    bindings: RoleBindings,
    *,
    repo_root: Path | None = None,
    tool_root: Path | None = None,
    environment: EnvironmentConfig | None = None,
    run_dir: Path | None = None,
) -> Workflow:
    """Compile the validate scenario into a Sonata workflow.

    The control plane is a resource the workflow is given, and the teardown is
    the release half of the resources it holds. Each backend adds its own graph
    to one shared request.
    """
    if config.workflow != "validate" or config.backend is None:
        raise ValueError("validate plan requires a validate scenario with a backend")
    if config.control_plane_runtime == "native":
        raise ValueError(
            "validate native requires the recipe scenario "
            "deployment-lifecycle-k8s-native.yaml"
        )
    selection = _select(
        config,
        bindings,
        repo_root,
        tool_root,
        environment or EnvironmentConfig(provider="local"),
        run_dir,
    )
    functions, services = selection.functions, selection.services
    request = ValidateWorkflowRequest(
        backend=config.backend,
        build=config.build,
        functions=(*functions.values(), *services.values()),
        envelope_checks=(
            *(_handler_envelope_checks(functions) if config.handler_envelope else ()),
            *_service_envelope_checks(services),
        ),
        async_checks=_async_checks(functions, config, selection.functions_root)
        if config.async_load
        else (),
        source_fingerprint=source_fingerprint(selection.root),
        persistent_recovery=config.persistent_recovery,
    )
    build_graph = {
        "k8s": _kubernetes_graph,
        "containerd": _containerd_graph,
        "container": _container_graph,
    }[config.backend]
    graph = build_graph(selection, request)
    return build_validate_workflow(
        graph.request,
        graph.bindings,
        cwd=selection.root,
        local_endpoint="http://127.0.0.1:8080",
        requires=graph.requires,
        control_plane_process=graph.control_plane_process,
    )


# ---------------------------------------------------------------- Kubernetes


def _minikube_recipe(selection: _Selection, recipe: Path, tag: str) -> _RecipeCluster:
    """Assemble on this host and load the images into the selected Minikube."""
    run_dir = selection.run_dir
    kubeconfig = run_dir / "selected-kubeconfig.json"
    target = minikube_target_resource(
        executor=selection.executor, kubeconfig=kubeconfig
    )
    bindings = RoleBindings(
        {
            role: PinnedKubeconfigExecutor(
                selection.bindings.executor_for(role), kubeconfig
            )
            for role in ("host", "stack")
        }
    )
    executor = RoleBoundCommandTaskExecutor(bindings)
    distribution = assembled_recipe_distribution_resource(
        run=recipe_run_resource(
            source=selection.root,
            recipe=recipe,
            run_dir=run_dir / "recipe",
            tag=tag,
            requires=(target,),
        ),
        executor=executor,
        functions=selection.selected,
        required_modules=_KUBERNETES_MODULES,
        services=(_QUEUE_SERVICE,),
        platform_sources=selection.platform_sources,
    )
    images = minikube_images_resource(
        target=target, distribution=distribution, executor=executor, run_dir=run_dir
    )
    return _RecipeCluster(
        bindings=bindings,
        role="host",
        distribution=distribution,
        published=images,
        chart=(run_dir / "recipe/source/deploy/helm/nanofaas").resolve(),
        target=target,
        kubeconfig=kubeconfig,
    )


def _remote_recipe(
    selection: _Selection,
    recipe: Path,
    tag: str,
    *,
    required_modules: frozenset[str],
    services: tuple[tuple[str, str], ...] = (),
    evidence: tuple[tuple[str, Path], ...] = (),
    requires: tuple[Resource, ...] = (),
) -> tuple[Resource, PurePosixPath]:
    """Assemble on the stack VM; return the distribution and its remote root."""
    request = vm_request_for_role(selection.environment, "stack")
    run_dir = selection.run_dir / "recipe"
    provider = provider_for_environment(selection.environment, selection.root)
    remote = remote_recipe_run_resource(
        run=recipe_run_resource(
            source=selection.root, recipe=recipe, run_dir=run_dir, tag=tag
        ),
        provider=provider,
        request=request,
        run_dir=run_dir,
        tag=tag,
        evidence=evidence,
        requires=requires,
    )
    distribution = remote_recipe_distribution_resource(
        run=remote,
        provider=provider,
        request=request,
        functions=selection.selected,
        required_modules=required_modules,
        services=services,
        containerd_maven_repository=repository_for_build(selection.environment)
        if requires_containerd_maven(selection.config)
        else None,
        platform_sources=selection.platform_sources,
    )
    return distribution, remote_recipe_root(request, tag)


def _vm_recipe(selection: _Selection, recipe: Path, tag: str) -> _RecipeCluster:
    """Assemble on the stack VM, into the registry its cluster pulls from."""
    distribution, remote_root = _remote_recipe(
        selection,
        recipe,
        tag,
        required_modules=_KUBERNETES_MODULES,
        services=(_QUEUE_SERVICE,),
        evidence=(
            ("k8s-queue-burst.json", selection.run_dir / "k8s-queue-burst.json"),
        ),
    )
    return _RecipeCluster(
        bindings=selection.bindings,
        role="stack",
        distribution=distribution,
        published=distribution,
        chart=remote_root / "source/deploy/helm/nanofaas",
        remote_root=remote_root,
    )


def _with_recipe_cluster(
    selection: _Selection,
    request: ValidateWorkflowRequest,
    cluster: _RecipeCluster,
    tag: str,
) -> _Graph:
    """Install the recipe's images from its own chart in a run-owned namespace."""
    namespace = f"nanofaas-recipe-{tag.removeprefix('recipe-')}"
    namespace_resource = recipe_namespace_resource(
        namespace=namespace,
        executor=RoleBoundCommandTaskExecutor(cluster.bindings),
        role=cluster.role,
        target=cluster.target,
        requires=(cluster.published,),
    )
    if _QUEUE_NAME in selection.components:
        raise ValueError(f"Reserved queue probe name: {_QUEUE_NAME}")
    return _Graph(
        replace(
            request,
            recipe=RecipeBinding(
                distribution=cluster.distribution,
                functions={**selection.components, _QUEUE_NAME: _QUEUE_SERVICE},
                services=frozenset({_QUEUE_NAME}),
                run_dir=selection.run_dir,
                target=cluster.target,
                remote_root=cluster.remote_root,
                kubeconfig=cluster.kubeconfig,
            ),
            namespace=namespace,
            helm_chart=str(cluster.chart),
            execution_role=cluster.role,
        ),
        cluster.bindings,
        requires=(namespace_resource,),
    )


def _queue_probe(
    selection: _Selection, image_tag: str, *, prebuilt: bool
) -> SonataFunction:
    """Describe the concurrency-one service whose queue the workflow bursts."""
    warm = (selection.functions_root or selection.root) / "services/java/warm-echo"
    image = f"{LOCAL_REGISTRY}/nanofaas/java-warm-echo:{image_tag}"
    return SonataFunction(
        name=_QUEUE_NAME,
        image=image,
        payload='{"input":{"message":"warmup"}}',
        build_argv=()
        if prebuilt
        else (str(warm / "gradlew"), "-p", str(warm), "bootJar", "--quiet"),
        image_build_argv=None
        if prebuilt
        else ("docker", "build", "-t", image, str(warm)),
        concurrency=1,
    )


def _helm_values(
    config: ScenarioConfig, request: ValidateWorkflowRequest
) -> dict[str, str]:
    """Return the chart values this workflow exists to exercise.

    The JUnit queue contracts need admission on, and the metric assertions need
    the advanced profile. Derived from the request so the chart and the pushed
    image can never name different things.
    """
    prebuilt = request.recipe is not None
    resources = config.resources.get("control-plane")
    values = control_plane_helm_values(
        namespace=request.namespace,
        control_plane_image=None
        if prebuilt
        else request.control_plane_image_reference(),
        image_pull_policy="IfNotPresent" if prebuilt else "Always",
        metrics_profile="advanced",
        sync_queue_admission_enabled=not config.retry_backoff_burst,
        sync_queue_max_depth=512 if config.retry_backoff_burst else None,
        control_plane_resources=resources.model_dump(by_alias=True, exclude_none=True)
        if resources is not None
        else None,
    )
    if not config.retry_backoff_burst:
        return values
    # Keep depth bounded but do not reject a cold function on its infinite
    # estimated wait before it has throughput samples.
    overrides = {
        "SYNC_QUEUE_MAX_QUEUE_WAIT": "30s",
        "SYNC_QUEUE_MAX_ESTIMATED_WAIT": "10m",
    }
    for key, value in list(values.items()):
        if key.endswith(".name") and value in overrides:
            values[key.removesuffix(".name") + ".value"] = overrides[value]
    slot = sum(
        key.startswith("controlPlane.extraEnv[") and key.endswith(".name")
        for key in values
    )
    values[f"controlPlane.extraEnv[{slot}].name"] = (
        "LOGGING_LEVEL_IT_UNIMIB_DATAI_NANOFAAS_EXECUTION"
    )
    values[f"controlPlane.extraEnv[{slot}].value"] = "DEBUG"
    return values


def _kubernetes_graph(
    selection: _Selection, request: ValidateWorkflowRequest
) -> _Graph:
    """Install the chart, with the queue probe beside the selected functions."""
    config, environment = selection.config, selection.environment
    graph = _Graph(
        replace(request, additional_modules=("sync-queue",)), selection.bindings
    )
    image_tag = "e2e"
    if config.recipe_profile is not None:
        image_tag = recipe_run_tag(selection.run_dir)
        assemble = _minikube_recipe if environment.provider == "local" else _vm_recipe
        graph = _with_recipe_cluster(
            selection,
            graph.request,
            assemble(selection, config.recipe_profile, image_tag),
            image_tag,
        )
    elif environment.provider not in {"local", "external"}:
        chart = platform_chart(
            vm_request_for_role(environment, "stack"), selection.root
        )
        graph = replace(graph, request=replace(graph.request, helm_chart=chart))
    assets = (
        bundled_assets_root()
        if environment.provider == "local"
        else Path(environment.target("stack").remote_home) / "nanolab-assets"
    )
    request = replace(
        graph.request,
        queue_probe=_queue_probe(
            selection, image_tag, prebuilt=graph.request.recipe is not None
        ),
        queue_burst_script=None
        if config.retry_backoff_burst
        else assets / "k6/k8s-queue-burst.js",
        retry_backoff_assets=assets / "diagnostics"
        if config.retry_backoff_burst
        else None,
        native_assets=assets / "diagnostics",
    )
    return replace(
        graph,
        request=replace(
            request, helm_values=helm_set_args(_helm_values(config, request))
        ),
    )


# ---------------------------------------------------------------- containerd


def _containerd_graph(
    selection: _Selection, request: ValidateWorkflowRequest
) -> _Graph:
    """Start the control plane as a process beside the VM's rootless containerd."""
    config, environment = selection.config, selection.environment
    executor = selection.executor
    recipe, tag = config.recipe_profile, recipe_run_tag(selection.run_dir)
    run = run_for_environment(selection.root, environment)
    if recipe is not None:
        remote_root = remote_recipe_root(vm_request_for_role(environment, "stack"), tag)
        built = "distribution" if selection.platform_sources is not None else "source"
        run = replace(run, platform=None, repo_root=Path(remote_root / built))
    registry = registry_resource(run, executor=executor, role="stack")
    requires: tuple[Resource, ...] = (registry,)
    distribution = None
    if recipe is not None:
        distribution, remote_root = _remote_recipe(
            selection,
            recipe,
            tag,
            required_modules=frozenset(
                {"containerd-deployment-provider", "build-metadata"}
            ),
            requires=requires,
        )
        requires = (registry, distribution)
        request = replace(
            request,
            recipe=RecipeBinding(
                distribution=distribution,
                functions=selection.components,
                run_dir=selection.run_dir,
                remote_root=remote_root,
            ),
        )
    return _Graph(
        replace(
            request,
            additional_modules=("async-queue",) if config.async_load else (),
            containerd_maven_repository=repository_for_build(environment)
            if recipe is None
            else None,
            push_function_images=True,
            rootless_run=run,
        ),
        selection.bindings,
        requires=requires,
        control_plane_process=partial(
            control_plane_resource,
            run,
            distribution=distribution
            if selection.platform_sources is not None
            else None,
            executor=executor,
            role="stack",
            requires=requires,
        ),
    )


# ---------------------------------------------------------------- containers


def _container_recipe(
    selection: _Selection, recipe: Path, registry: Resource
) -> Resource:
    """Assemble and push the recipe's images to the run's own registry."""
    run_dir, executor = selection.run_dir, selection.executor
    tag = recipe_run_tag(run_dir)
    if is_multiarch_recipe(recipe):
        return multiarch_recipe_distribution_resource(
            source=selection.root,
            recipe=recipe,
            run_dir=run_dir,
            tag=tag,
            executor=executor,
            functions=(("word-stats", "java"),),
            platform_sources=selection.platform_sources,
            builder=recipe_builder_resource(
                executor=executor, run_dir=run_dir, tag=tag, requires=(registry,)
            ),
        )
    return recipe_distribution_resource(
        source=selection.root,
        recipe=recipe,
        run_dir=run_dir / "recipe",
        tag=tag,
        executor=executor,
        functions=selection.selected,
        platform_sources=selection.platform_sources,
        services=(
            *((name, "java") for name in selection.services),
            *((name, "dockerfile") for name in selection.standalone_services),
        ),
        requires=(registry,),
    )


def _container_graph(selection: _Selection, request: ValidateWorkflowRequest) -> _Graph:
    """Run the platform as a Compose project against a run-owned registry.

    Everything here touches the host daemon's shared state: the fixed registry,
    the managed containers and the fixed-port project.
    """
    config, root = selection.config, selection.root
    executor = selection.executor
    endpoints, registry = local_registry(executor)
    name = "nanofaas-recovery" if config.persistent_recovery else "nanofaas-validate"
    env = (
        {"NANOFAAS_CONTROL_PLANE_MODULES": _ASYNC_CONTROL_PLANE_MODULES}
        if config.async_load
        else {}
    )
    if config.recipe_profile is None:
        project = platform_compose_project(name, root, env=env)
    else:
        project = DockerComposeProject(
            name=name,
            file=Path("deploy/compose/compose.yaml"),
            ready_url="http://127.0.0.1:8081/actuator/health/readiness",
            env=env,
        )
    cleanup = watchdog = distribution = None
    if config.persistent_recovery:
        cleanup = managed_container_cleanup_resource(
            tuple(function.name for function in selection.functions.values()),
            executor=executor,
            role="host",
            cwd=root,
            requires=(endpoints,),
        )
        request = replace(request, recovery_project=project)
    if config.recipe_profile is not None:
        run_dir = selection.run_dir
        distribution = _container_recipe(selection, config.recipe_profile, registry)
        request = replace(
            request,
            recipe=RecipeBinding(
                distribution=distribution,
                functions={
                    **{
                        service.name: (name, "java")
                        for name, service in selection.services.items()
                    },
                    **selection.components,
                },
                services=frozenset(s.name for s in selection.services.values()),
                project=project,
                run_dir=run_dir,
            ),
        )
        compose = recipe_compose_resource(
            project,
            distribution=distribution,
            executor=executor,
            cwd=root,
            requires=(registry,),
            endpoints=endpoints,
        )
        if selection.standalone_services:
            watchdog = recipe_watchdog_resource(
                distribution=distribution,
                executor=executor,
                source=selection.watchdog_root or run_dir / "recipe/source",
                run_dir=run_dir,
                container=f"nanolab-watchdog-{recipe_run_tag(run_dir)}",
            )
    else:
        compose = docker_compose_resource(
            project,
            executor=executor,
            cwd=root,
            requires=(registry,) if cleanup is None else (registry, cleanup),
            endpoints=endpoints,
        )
    return _Graph(
        replace(request, build_control_plane=False, push_function_images=True),
        selection.bindings,
        requires=tuple(
            resource
            for resource in (registry, distribution, watchdog, cleanup, compose)
            if resource is not None
        ),
    )
