"""NanoFaaS recipe build commands and their distribution contract."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING, Any, Generic, Literal, overload, override

import yaml
from sonata_engine import Resource, Task, TaskInputs, TaskOutcome
from sonata_tasks.command import CommandTask
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.execution.ports import CommandTaskExecutor
from typing_extensions import TypeVar

from nanolab.core.deployment import LOCAL_REGISTRY
from nanolab.images.control_plane_variants import jvm_tier
from nanolab.tasks.compose import DockerComposeProject
from nanolab.tasks.resource_tasks import resource_of
from nanolab.workspace.recipe import (
    RecipeRun,
    prepare_recipe_run,
    require_recipe_v3,
    staged_source_identity,
)

if TYPE_CHECKING:
    from nanolab.tasks.recipes.multiarch import MultiarchComponent


@dataclass(frozen=True, slots=True)
class RecipeImage:
    """One locally built image and its optional published digest."""

    reference: str
    id: str
    status: str
    digest: str | None


@dataclass(frozen=True, slots=True)
class RecipeFile:
    """An artifact path relative to the distribution report."""

    path: str
    sha256: str


_Image = TypeVar(
    "_Image", bound=RecipeImage | None, default=RecipeImage, covariant=True
)


@dataclass(frozen=True, slots=True)
class RecipeComponent(Generic[_Image]):
    """One component selected by a recipe."""

    kind: str
    name: str
    sdk: str
    mode: str | None
    image: _Image
    variant: str | None
    optimization: str | None
    native: dict[str, object] | None = None
    files: tuple[RecipeFile, ...] = ()
    source: dict[str, object] | None = None
    sdk_source: dict[str, object] | None = None
    rust: dict[str, object] | None = None
    artifact: str | None = None


@dataclass(frozen=True, slots=True)
class RecipeDistribution(Generic[_Image]):
    """Validated single-platform distribution written by NanoFaaS."""

    report: Path
    recipe_sha256: str
    tag: str
    source: dict[str, object] | None
    modules: tuple[str, ...]
    components: tuple[RecipeComponent[_Image], ...]
    report_sha256: str | None = None
    # Paths on the Helm node, never supplied by distribution.json.
    helm_inputs: tuple[PurePath, PurePath] | None = None

    def control_plane(self) -> RecipeComponent[_Image]:
        """Return the one control plane."""
        matches = [
            component
            for component in self.components
            if (component.kind, component.name) == ("control-plane", "control-plane")
        ]
        if len(matches) != 1 or (matches[0].sdk, matches[0].mode) not in (
            ("java", "jvm"),
            ("java", "native"),
            ("rust", "rust"),
        ):
            raise ValueError("Recipe distribution expected one supported control plane")
        return matches[0]

    def function(self, name: str, sdk: str) -> RecipeComponent[_Image]:
        """Find a function, accepting catalog exec as the recipe Bash SDK."""
        return self._component("function", name, "bash" if sdk == "exec" else sdk)

    def service(self, name: str, sdk: str) -> RecipeComponent[_Image]:
        """Find a service without confusing it with a same-named function."""
        return self._component("service", name, sdk)

    def _component(self, kind: str, name: str, sdk: str) -> RecipeComponent[_Image]:
        matches = [
            c for c in self.components if (c.kind, c.name, c.sdk) == (kind, name, sdk)
        ]
        if len(matches) != 1:
            raise ValueError(f"Recipe distribution expected one {kind} {name}/{sdk}")
        return matches[0]


def require_object(value: object, label: str) -> dict[str, Any]:
    """Return `value` if it is a mapping; otherwise refuse the distribution."""
    if not isinstance(value, dict):
        raise ValueError(f"Recipe distribution {label} must be an object")
    return value


def require_string(value: object, label: str) -> str:
    """Return `value` if it is a nonempty string; otherwise refuse it."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"Recipe distribution {label} must be a nonempty string")
    return value


def verify_recipe_identity(
    recipe: Path,
    tag: str,
    modules: list[str],
    components: Sequence[RecipeComponent[RecipeImage | None] | MultiarchComponent],
) -> None:
    """Compare the report's build selection to the actual profile inputs."""
    profile = require_object(
        yaml.safe_load(recipe.read_text(encoding="utf-8")), "profile"
    )
    require_recipe_v3(profile)
    control = require_object(profile.get("controlPlane"), "profile controlPlane")
    selected_modules = control.get("modules", [])
    if sorted(modules) != sorted(selected_modules) or len(modules) != len(set(modules)):
        raise ValueError("Recipe distribution modules differ from recipe")
    registry = profile.get("registry")
    if registry is None:
        prefix = f"nanofaas/{require_string(profile.get('name'), 'profile name')}"
        image_tag = "local"
    else:
        prefix = require_string(
            require_object(registry, "profile registry").get("repository"), "repository"
        )
        image_tag = tag

    expected: dict[tuple[str, str, str], tuple[str | None, str | None]] = {}

    def add(kind: str, item: dict[str, Any], name: str, sdk: str) -> None:
        build = item.get("build")
        mode = (
            require_object(build, f"{name} build").get("mode")
            if build is not None
            else "container"
        )
        if (kind, name, sdk) in expected:
            raise ValueError(f"Duplicate profile component {name}/{sdk}")
        if kind in ("cli", "control-plane") and "container" not in item:
            expected[(kind, name, sdk)] = (mode, None)
            return
        container = require_object(item.get("container"), f"{name} container")
        image_name = require_string(container.get("image"), f"{name} image")
        expected[(kind, name, sdk)] = (mode, f"{prefix}/{image_name}:{image_tag}")

    build = require_object(control.get("build"), "profile controlPlane build")
    build_mode = build.get("mode")
    if build_mode not in ("jvm", "native", "rust"):
        raise ValueError("Unsupported recipe control plane build mode")
    add(
        "control-plane",
        control,
        "control-plane",
        "rust" if build_mode == "rust" else "java",
    )
    if "cli" in profile:
        cli = require_object(profile["cli"], "cli")
        cli_mode = require_object(cli.get("build"), "cli build").get("mode")
        if cli_mode not in ("jvm", "native", "rust"):
            raise ValueError("Unsupported CLI build mode")
        add("cli", cli, "nanofaas-cli", "rust" if cli_mode == "rust" else "java")
    for kind, field in (("function", "functions"), ("service", "services")):
        for item in profile.get(field, []):
            entry = require_object(item, f"profile {field} entry")
            add(
                kind,
                entry,
                require_string(entry.get("name"), "name"),
                require_string(entry.get("sdk"), "sdk"),
            )
    if set(expected) != {(c.kind, c.name, c.sdk) for c in components}:
        raise ValueError("Recipe distribution components differ from recipe")
    for component in components:
        mode, reference = expected[(component.kind, component.name, component.sdk)]
        actual = component.image.reference if component.image is not None else None
        if component.mode != mode or actual != reference:
            raise ValueError(
                f"Recipe distribution {component.name} differs from recipe"
            )

    variant = build.get("variant")
    native = require_object(build.get("native", {}), "profile native build")
    optimization = None
    if variant is not None or "optimization" in native:
        if build_mode == "native":
            optimization = str(native.get("optimization", "3"))
        elif build_mode == "jvm":
            jvm = require_object(control.get("jvm", {}), "profile controlPlane jvm")
            optimization = jvm_tier(jvm.get("args", []))
    control_component = next(c for c in components if c.kind == "control-plane")
    if (
        build_mode == "rust"
        and "profile" in build
        and isinstance(control_component, RecipeComponent)
        and (control_component.rust or {}).get("profile") != build["profile"]
    ):
        raise ValueError("Recipe distribution Rust profile differs from recipe")
    if (
        control_component.variant != variant
        or control_component.optimization != optimization
    ):
        raise ValueError(
            "Recipe distribution control-plane metadata differs from recipe"
        )


def require_source(source: object, expected: Mapping[str, object]) -> None:
    """Require a report to name the revision and dirty state its run staged."""
    if (
        not isinstance(source, dict)
        or type(source.get("dirty")) is not bool
        or any(source.get(key) != expected.get(key) for key in ("revision", "dirty"))
    ):
        raise ValueError("Recipe source differs from captured inputs")


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Refuse JSON keys that would otherwise silently overwrite evidence."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key}")
        result[key] = value
    return result


@overload
def read_distribution(
    report: Path,
    *,
    recipe: Path,
    tag: str,
    published: bool,
    expected_source: Mapping[str, object] | None = None,
    allow_files: Literal[False] = False,
) -> RecipeDistribution: ...


@overload
def read_distribution(
    report: Path,
    *,
    recipe: Path,
    tag: str,
    published: bool,
    expected_source: Mapping[str, object] | None = None,
    allow_files: Literal[True],
) -> RecipeDistribution[RecipeImage | None]: ...


def read_distribution(
    report: Path,
    *,
    recipe: Path,
    tag: str,
    published: bool,
    expected_source: Mapping[str, object] | None = None,
    allow_files: bool = False,
) -> RecipeDistribution[RecipeImage | None]:
    """Reject stale, partial or incompatible reports before any deployment.

    With `expected_source`, the report must also name the source its run
    staged, as `staged_source_identity` reads it from the receipt.
    """
    distribution, _ = read_distribution_report(
        report,
        recipe=recipe,
        tag=tag,
        published=published,
        expected_source=expected_source,
        allow_files=allow_files,
    )
    return distribution


def read_distribution_report(
    report: Path,
    *,
    recipe: Path,
    tag: str,
    published: bool,
    expected_source: Mapping[str, object] | None = None,
    allow_files: bool = False,
) -> tuple[RecipeDistribution[RecipeImage | None], dict[str, Any]]:
    """Validate one snapshot and expose its metadata for additional release checks."""
    try:
        raw_report = report.read_bytes()
        data = require_object(
            json.loads(raw_report, object_pairs_hook=unique_json_object), "report"
        )
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read recipe distribution {report}") from error
    if type(data.get("schemaVersion")) is not int or data["schemaVersion"] != 2:
        raise ValueError("Unsupported recipe distribution schemaVersion")
    recipe_data = require_object(data.get("recipe"), "recipe")
    require_recipe_v3(recipe_data)
    expected_sha = hashlib.sha256(recipe.read_bytes()).hexdigest()
    if recipe_data.get("sha256") != expected_sha:
        raise ValueError("Recipe distribution hash does not match profile")
    if data.get("tag") != tag:
        raise ValueError("Recipe distribution tag does not match run")
    modules = data.get("modules")
    if not isinstance(modules, list) or not all(isinstance(m, str) for m in modules):
        raise ValueError("Recipe distribution modules are invalid")
    rows = data.get("components")
    if not isinstance(rows, list):
        raise ValueError("Recipe distribution components are invalid")
    components: list[RecipeComponent[RecipeImage | None]] = []
    keys: set[tuple[str, str, str]] = set()
    references: set[str] = set()
    for index, row in enumerate(rows):
        item = require_object(row, f"components[{index}]")
        kind = require_string(item.get("kind"), "component kind")
        name = require_string(item.get("name"), "component name")
        sdk = require_string(item.get("sdk"), "component sdk")
        key = (kind, name, sdk)
        if key in keys:
            raise ValueError(f"Duplicate recipe component {key}")
        keys.add(key)
        files: tuple[RecipeFile, ...] = ()
        if allow_files:
            if published:
                raise ValueError("Published distributions require images")
            records = item.get("files", [])
            if not isinstance(records, list):
                raise ValueError("Invalid component files")
            files = tuple(
                RecipeFile(
                    require_string(
                        require_object(record, "file").get("path"), "artifact path"
                    ),
                    require_string(record.get("sha256"), "artifact checksum"),
                )
                for record in records
            )
        local_file = allow_files and files and kind in ("control-plane", "cli")
        image_record = None
        if not (local_file and item.get("image") is None):
            image_record = _read_image(item, name, references, published)
        component_source = None
        if allow_files or "source" in item:
            component_source = require_object(item.get("source"), "component source")
            if kind == "control-plane":
                require_string(
                    component_source.get("revision"), "server source revision"
                )
                if type(component_source.get("dirty")) is not bool:
                    raise ValueError("Invalid server source dirty flag")
        components.append(
            RecipeComponent(
                kind=kind,
                name=name,
                sdk=sdk,
                mode=item.get("mode"),
                image=image_record,
                variant=item.get("variant"),
                optimization=item.get("optimization"),
                native=require_object(item["native"], "native")
                if "native" in item
                else None,
                files=files,
                source=component_source,
                sdk_source=require_object(item.get("sdkSource"), "SDK source")
                if (allow_files and kind == "function") or "sdkSource" in item
                else None,
                rust=require_object(item.get("rust"), "Rust metadata")
                if sdk == "rust"
                and (local_file or (kind == "control-plane" and "rust" in item))
                else None,
                artifact=item.get("artifact"),
            )
        )
    source = data.get("source")
    if expected_source is not None:
        require_source(source, expected_source)
    if source is not None:
        source = require_object(source, "source")
    verify_recipe_identity(recipe, tag, modules, components)
    return RecipeDistribution(
        report=report,
        report_sha256=hashlib.sha256(raw_report).hexdigest(),
        recipe_sha256=expected_sha,
        tag=tag,
        source=source,
        modules=tuple(modules),
        components=tuple(components),
    ), data


def _read_image(
    item: dict[str, Any], name: str, references: set[str], published: bool
) -> RecipeImage:
    image = require_object(item.get("image"), f"{name} image")
    if "platforms" in image:
        raise ValueError("Multi-platform recipe distributions are not supported")
    reference = require_string(image.get("reference"), f"{name} image reference")
    if reference in references:
        raise ValueError(f"Duplicate recipe image {reference}")
    references.add(reference)
    image_id = require_string(image.get("id"), f"{name} image id")
    status = "published" if published else "built"
    if image.get("status") != status:
        raise ValueError(f"{name} image status must be {status}")
    digest = image.get("digest")
    if published:
        digest = require_string(digest, f"{name} image digest")
    elif digest is not None:
        raise ValueError(f"{name} built image cannot have a published digest")
    return RecipeImage(reference, image_id, status, digest)


class _RecipeTask(Task[RecipeDistribution]):
    target: Literal["assembleRecipe", "publishRecipe"]
    published: bool

    def __init__(self, run: RecipeRun, *, executor: CommandTaskExecutor) -> None:
        self.run_config = run
        self.executor = executor
        self.title = f"{self.target} {run.recipe.name}"

    @override
    def run(self, inputs: TaskInputs) -> TaskOutcome[RecipeDistribution]:
        run = self.run_config
        report = execute_recipe(
            run, target=self.target, executor=self.executor, inputs=inputs
        )
        return TaskOutcome(
            value=read_distribution(
                report,
                recipe=run.recipe,
                tag=run.tag,
                published=self.published,
                expected_source=staged_source_identity(run),
            )
        )

    @override
    def _fingerprint_payload(self) -> object:
        run = self.run_config
        return {"target": self.target, "recipe": str(run.recipe), "tag": run.tag}


class AssembleRecipeTask(_RecipeTask):
    """Build one recipe and read its local distribution."""

    target = "assembleRecipe"
    published = False


class PublishRecipeTask(_RecipeTask):
    """Build and publish one recipe, then require verified digests."""

    target = "publishRecipe"
    published = True


def execute_recipe(
    run: RecipeRun,
    *,
    target: Literal["assembleRecipe", "publishRecipe"],
    executor: CommandTaskExecutor,
    inputs: TaskInputs,
    builder: str | None = None,
) -> Path:
    """Run Gradle once and retain diagnostics outside regenerated output."""
    report = run.output_dir / "distribution.json"
    report.unlink(missing_ok=True)
    command = CommandTask(
        argv=recipe_command(
            target,
            recipe=str(run.recipe),
            output=str(run.output_dir),
            tag=run.tag,
            builder=builder,
        ),
        executor=executor,
        role="host",
        options=CommandOptions(cwd=run.source_dir),
        title=f"{target} {run.recipe.name}",
    )
    log = run.output_dir.parent / "gradle.log"
    try:
        result = command.run(inputs).value
    except RuntimeError as error:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(str(error) + "\n")
        raise
    if result is None:
        raise RuntimeError(f"{target} produced no command result")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(result.stdout + "\n" + result.stderr)
    return report


def recipe_command(
    target: Literal["assembleRecipe", "publishRecipe"],
    *,
    recipe: str,
    output: str,
    tag: str,
    containerd_maven_repository: Path | None = None,
    native_build_memory: str | None = None,
    native_parallelism: int | None = None,
    builder: str | None = None,
) -> tuple[str, ...]:
    """Build a recipe with the selected backend dependencies."""
    return (
        "./gradlew",
        target,
        f"-Precipe={recipe}",
        f"-PrecipeTag={tag}",
        f"-PrecipeOutput={output}",
        *((f"-PrecipeBuilder={builder}",) if builder is not None else ()),
        *(
            (
                "-PcontainerdMavenLocal=true",
                f"-Dmaven.repo.local={containerd_maven_repository}",
            )
            if containerd_maven_repository is not None
            else ()
        ),
        *(
            (f"-PnativeBuildMemory={native_build_memory}",)
            if native_build_memory is not None
            else ()
        ),
        *(
            (f"-PnativeParallelism={native_parallelism}",)
            if native_parallelism is not None
            else ()
        ),
        "--no-daemon",
    )


@dataclass(frozen=True, slots=True)
class RecipeBinding:
    """A published distribution and the selected runtime consumers."""

    distribution: Resource[RecipeDistribution]
    functions: dict[str, tuple[str, str]]
    run_dir: Path
    project: DockerComposeProject | None = None
    target: Resource[Any] | None = None
    remote_root: PurePosixPath | None = None
    services: frozenset[str] = frozenset()
    # The file the target captured; every Kubernetes command reads it.
    kubeconfig: Path | None = None


def require_pinned_source(
    source: Mapping[str, object] | None, key: str, pins: Mapping[str, object]
) -> None:
    """Compare the effective build input to the platform BOM, including overrides."""
    pin = require_object(pins.get(key), f"{key} source pin")
    if (
        not source
        or source.get("dirty") is not False
        or source.get("revision")
        != require_string(pin.get("rev"), f"{key} source revision")
        or source.get("origin")
        != require_string(pin.get("git"), f"{key} source origin")
        or source.get("version")
        != require_string(pin.get("version"), f"{key} source version")
    ):
        raise ValueError(f"Unexpected {key} source")


def require_validation_distribution(
    distribution: RecipeDistribution,
    *,
    functions: tuple[tuple[str, str], ...],
    services: tuple[tuple[str, str], ...] = (),
    required_modules: frozenset[str] = frozenset(
        {"build-metadata", "container-deployment-provider"}
    ),
    exact_modules: bool = False,
    platform_sources: Mapping[str, object] | None = None,
) -> None:
    """Require the exact components and local registry used by container validation."""
    control_planes = [
        component
        for component in distribution.components
        if component.kind == "control-plane"
    ]
    selected = {
        (component.name, component.sdk)
        for component in distribution.components
        if component.kind == "function"
    }
    expected = {(name, "bash" if sdk == "exec" else sdk) for name, sdk in functions}
    if selected != expected or len(selected) != len(functions):
        raise ValueError("Recipe distribution differs from selected functions")
    selected_services = {
        (component.name, component.sdk)
        for component in distribution.components
        if component.kind == "service"
    }
    if selected_services != set(services) or len(selected_services) != len(services):
        raise ValueError("Recipe distribution differs from selected services")
    if len(control_planes) != 1:
        raise ValueError("Recipe distribution needs one control plane")
    if platform_sources is not None:
        for component in distribution.components:
            if (component.kind, component.name, component.sdk) == (
                "service",
                "watchdog",
                "dockerfile",
            ):
                require_pinned_source(component.source, "sdks", platform_sources)
            elif component.kind in {"function", "service"}:
                require_pinned_source(component.source, "functions", platform_sources)
                require_pinned_source(component.sdk_source, "sdks", platform_sources)
            else:
                require_pinned_source(component.source, component.sdk, platform_sources)
    if not required_modules.issubset(distribution.modules):
        raise ValueError("Recipe distribution lacks required control-plane modules")
    if exact_modules and set(distribution.modules) != required_modules:
        raise ValueError("Recipe distribution has unexpected control-plane modules")
    if any(
        not component.image.reference.startswith(f"{LOCAL_REGISTRY}/")
        for component in distribution.components
    ):
        raise ValueError("Recipe distribution images must use the local registry")


def recipe_distribution_resource(
    *,
    source: Path,
    recipe: Path,
    run_dir: Path,
    tag: str,
    executor: CommandTaskExecutor,
    functions: tuple[tuple[str, str], ...],
    services: tuple[tuple[str, str], ...] = (),
    requires: tuple[Resource[Any], ...] = (),
    required_modules: frozenset[str] = frozenset(
        {"build-metadata", "container-deployment-provider"}
    ),
    exact_modules: bool = False,
    platform_sources: Mapping[str, object] | None = None,
) -> Resource[RecipeDistribution]:
    """Publish a recipe after prerequisites are acquired and retain its report."""

    def acquire(inputs: TaskInputs) -> RecipeDistribution:
        run = prepare_recipe_run(source, recipe, run_dir, tag)
        result = PublishRecipeTask(run, executor=executor).run(inputs).value
        if result is None:
            raise RuntimeError("publishRecipe produced no distribution")
        require_validation_distribution(
            result,
            functions=functions,
            services=services,
            required_modules=required_modules,
            exact_modules=exact_modules,
            platform_sources=platform_sources,
        )
        return result

    return resource_of(
        f"Publish recipe {recipe.name}",
        acquire,
        lambda _inputs, _value: None,
        requires=requires,
    )


def recipe_run_resource(
    *,
    source: Path,
    recipe: Path,
    run_dir: Path,
    tag: str,
    requires: tuple[Resource[Any], ...] = (),
) -> Resource[RecipeRun]:
    """Capture the selected source only when the workflow acquires it."""
    return resource_of(
        f"Stage recipe {recipe.name}",
        lambda _inputs: prepare_recipe_run(source, recipe, run_dir, tag),
        lambda _inputs, _value: None,
        requires=requires,
    )


def staged_helm_inputs(
    local_source: Path,
    source: PurePath,
    output: PurePath,
) -> tuple[PurePath, PurePath] | None:
    """Locate the converter in the verified checkout before running Gradle."""
    script = "scripts/helm_values.py"
    if not (local_source / script).is_file():
        return None
    return source / script, output / "distribution.json"


def assembled_recipe_distribution_resource(
    *,
    run: Resource[RecipeRun],
    executor: CommandTaskExecutor,
    functions: tuple[tuple[str, str], ...],
    required_modules: frozenset[str],
    services: tuple[tuple[str, str], ...] = (),
    platform_sources: Mapping[str, object] | None = None,
    requires: tuple[Resource[Any], ...] = (),
) -> Resource[RecipeDistribution]:
    """Build a staged recipe and expose its checked local distribution."""

    def acquire(inputs: TaskInputs) -> RecipeDistribution:
        staged = inputs.resource(run)
        helm_inputs = staged_helm_inputs(
            staged.source_dir, staged.source_dir, staged.output_dir
        )
        result = AssembleRecipeTask(staged, executor=executor).run(inputs).value
        if result is None:
            raise RuntimeError("assembleRecipe produced no distribution")
        require_validation_distribution(
            result,
            functions=functions,
            services=services,
            platform_sources=platform_sources,
            required_modules=required_modules,
        )
        return replace(result, helm_inputs=helm_inputs)

    return resource_of(
        "Assemble staged recipe",
        acquire,
        lambda _inputs, _value: None,
        requires=(run, *requires),
    )
