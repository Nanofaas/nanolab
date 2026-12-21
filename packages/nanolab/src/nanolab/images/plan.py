"""Expand the live repository into the image build cells a release ships.

The plan is derived from the checkout rather than a static manifest: the
targets are the control plane, the watchdog, and every function that has an
example directory. Each target is then crossed with the requested
architectures and flavors into cells, which the Bake renderer and the build
runners consume without restating any of this structure themselves.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from nanolab.core.control_plane import control_plane_project
from nanolab.core.deployment import LOCAL_REGISTRY
from nanolab.functions.catalog import FunctionDefinition, catalog_root, list_functions
from nanolab.images.control_plane_variants import VARIANTS_BY_KEY, jvm_optimization
from nanolab.release.versioning import normalize_version

ImageArchitecture = Literal["amd64", "arm64"]
ImageFlavor = Literal["jvm", "native", "default"]

DEFAULT_ARCHITECTURES: tuple[ImageArchitecture, ...] = ("amd64", "arm64")
DEFAULT_REGISTRY = f"{LOCAL_REGISTRY}/nanofaas"

NATIVE_JAVA_DOCKERFILE = Path("deploy/native-java/Dockerfile")
JVM_RELEASE_PROFILE = VARIANTS_BY_KEY["jvm-g1-c2"]
NATIVE_RELEASE_PROFILE = VARIANTS_BY_KEY["native-o3-g1"]


@dataclass(frozen=True)
class NativeBuild:
    """How nanoFaaS builds one Java native image since commit `c3179fbb`.

    These are the three build args `scripts/native-java-image.sh` feeds to the
    shared Dockerfile. nanolab bakes them rather than shelling out to the
    script, so native cells stay inside the single buildx graph the release
    already digest-pins and verifies.
    """

    task: str
    binary: Path
    gradle_args: tuple[str, ...] = ()
    dockerfile: Path = NATIVE_JAVA_DOCKERFILE


@dataclass(frozen=True)
class ImageTarget:
    """One image a release builds, and the sources it builds from.

    A target is architecture- and flavor-agnostic; the cells crossed from it
    carry the resolved tag and image reference for a single build.
    """

    name: str
    flavors: tuple[ImageFlavor, ...]
    dockerfile: Path
    context: Path
    native_build: NativeBuild | None = None
    jvm_prerequisite_arguments: tuple[str, ...] = ()
    prepare: tuple[str, ...] | None = None
    handler: str | None = None
    catalog_project: Path | None = None


@dataclass(frozen=True)
class ImageCell:
    """One buildable combination of a target, an architecture and a flavor.

    The tag and image reference are resolved at expansion time, so every
    consumer of a cell builds and tags the exact same thing.
    """

    target: ImageTarget
    architecture: ImageArchitecture
    flavor: ImageFlavor
    tag: str
    image: str

    @property
    def platform(self) -> str:
        """The Docker platform string this cell targets, such as `linux/amd64`."""
        return f"linux/{self.architecture}"

    @property
    def native_build(self) -> NativeBuild | None:
        """The native build contract this cell compiles against, or None.

        Only native-flavored cells of a target that declares a native build
        carry one; every other cell returns None.
        """
        if self.flavor != "native":
            return None
        return self.target.native_build

    @property
    def dockerfile(self) -> Path:
        """The Dockerfile that builds this cell.

        Native cells use the shared GraalVM Dockerfile, since their target
        carries a native build; every other cell uses its target's own.
        """
        native = self.native_build
        return native.dockerfile if native is not None else self.target.dockerfile

    @property
    def context(self) -> Path:
        """The build context this cell's Dockerfile is resolved against.

        Native cells build from the repository root; every other cell builds
        from its target's own directory.
        """
        # The shared native Dockerfile does `COPY . .` — it only builds from the
        # repository root, never from the target's own directory.
        native = self.native_build
        if native and self.target.catalog_project:
            return self.target.catalog_project.parent
        return Path() if native is not None else self.target.context

    @property
    def build_args(self) -> dict[str, str]:
        """The build arguments this cell needs, keyed by argument name.

        JVM cells carry the release tuning profile, native cells the
        compilation contract the shared Dockerfile reads, and cells of any
        other flavor none at all.
        """
        if self.target.handler:
            return {"FUNCTION_HANDLER": self.target.handler}
        if self.flavor == "jvm":
            return {"JVM_TUNING": JVM_RELEASE_PROFILE.build_env["JVM_TUNING"]}
        native = self.native_build
        if native is None:
            return {}
        profile = NATIVE_RELEASE_PROFILE.build_env
        # Only the control plane's own build carries its identity into the
        # binary; function images are held fixed across variants and must not
        # pick up control-plane metadata (see control_plane_variants module doc).
        identity_args = (
            (
                "-PnanofaasBuildType=native",
                f"-PnanofaasBuildVariant={NATIVE_RELEASE_PROFILE.key}",
                f"-PnanofaasBuildOptimization={profile['NATIVE_OPTIMIZATION']}",
            )
            if self.target.name == "control-plane"
            else ()
        )
        return {
            "NATIVE_TASK": native.task,
            "NATIVE_BINARY": native.binary.as_posix(),
            "GRADLE_ARGS": " ".join(
                (
                    *native.gradle_args,
                    f"-PnativeOptimization={profile['NATIVE_OPTIMIZATION']}",
                    f"-PnativeGc={profile['NATIVE_GC']}",
                    *identity_args,
                )
            ),
            "GRAALVM_DISTRIBUTION": "oracle",
        }

    @property
    def prerequisite_command(self) -> tuple[str, ...] | None:
        """The command that must finish before this cell's image build, or None.

        Catalog JVM builds must not leave a daemon for the command supervisor
        to terminate. Other catalog runtimes use their own preparation scripts.
        """
        if self.native_build is not None:
            return None
        if self.flavor != "jvm":
            return self.target.prepare
        if self.target.prepare:
            return (*self.target.prepare, "--no-daemon")
        identity_args = (
            (
                "-PnanofaasBuildType=jvm",
                f"-PnanofaasBuildVariant={JVM_RELEASE_PROFILE.key}",
                f"-PnanofaasBuildOptimization={jvm_optimization(JVM_RELEASE_PROFILE)}",
            )
            if self.target.name == "control-plane"
            else ()
        )
        return ("./gradlew", *self.target.jvm_prerequisite_arguments, *identity_args)


@dataclass(frozen=True)
class ImagePlan:
    """Every target a release builds, and the cells expanded from them."""

    version: str
    registry: str
    targets: tuple[ImageTarget, ...]
    cells: tuple[ImageCell, ...]

    @property
    def target_names(self) -> frozenset[str]:
        """The names of all targets in the plan, for validating selectors."""
        return frozenset(target.name for target in self.targets)


def build_image_plan(
    repo_root: Path,
    version: str,
    *,
    registry: str = DEFAULT_REGISTRY,
    selectors: Sequence[str] = (),
    architectures: Sequence[ImageArchitecture] = DEFAULT_ARCHITECTURES,
    flavors: Sequence[ImageFlavor] = ("jvm", "native", "default"),
) -> ImagePlan:
    """Expand the live repository catalog into immutable image build cells."""
    repo_root = Path(repo_root).resolve()
    _, version_tag = normalize_version(version)
    registry = registry.rstrip("/")
    if not registry:
        raise ValueError("image registry must not be empty")

    targets = _select_targets(_all_targets(repo_root), selectors)
    selected_flavors = frozenset(flavors)
    cells = tuple(
        _cell(target, architecture, flavor, version_tag, registry)
        for architecture in architectures
        for target in targets
        for flavor in target.flavors
        if flavor in selected_flavors
    )
    return ImagePlan(
        version=version_tag, registry=registry, targets=targets, cells=cells
    )


def _native_java_dockerfile(repo_root: Path) -> Path:
    candidates = (Path("tools/native-java/Dockerfile"), NATIVE_JAVA_DOCKERFILE)
    for candidate in candidates:
        if (repo_root / candidate).is_file():
            return candidate
    raise FileNotFoundError(
        "missing native image Dockerfile: "
        + ", ".join(str(path) for path in candidates)
    )


def _all_targets(repo_root: Path) -> tuple[ImageTarget, ...]:
    catalog = catalog_root(repo_root)
    project = control_plane_project(repo_root)
    warm = catalog / "services/java/warm-echo"
    watchdog = catalog / ".nanofaas/sdk/runtimes/watchdog"
    targets = [
        ImageTarget(
            name="control-plane",
            flavors=("jvm", "native"),
            dockerfile=project / "Dockerfile",
            context=project,
            native_build=NativeBuild(
                task=":control-plane:nativeCompile",
                binary=project / "build/native/nativeCompile/control-plane",
                gradle_args=("-PcontrolPlaneModules=all",),
            ),
            jvm_prerequisite_arguments=(
                ":control-plane:bootJar",
                "-PcontrolPlaneModules=all",
            ),
        ),
        _java_target("java-warm-echo", warm, "warm-echo"),
        ImageTarget(
            name="watchdog",
            flavors=("default",),
            dockerfile=watchdog / "Dockerfile",
            context=watchdog,
        ),
        *(
            _function_target(function)
            for function in list_functions(repo_root)
            if function.example_dir is not None
        ),
    ]
    if (repo_root / "catalog.yaml").is_file():
        # A standalone contract run selects only functions from its frozen tree.
        targets = [
            t
            for t in targets
            if t.name not in {"control-plane", "watchdog", "java-warm-echo"}
        ]
        native_dockerfile = NATIVE_JAVA_DOCKERFILE
    else:
        native_dockerfile = _native_java_dockerfile(repo_root)
    targets = [
        replace(
            target,
            native_build=replace(target.native_build, dockerfile=native_dockerfile),
        )
        if target.name == "control-plane" and target.native_build is not None
        else target
        for target in targets
    ]
    targets.sort(key=lambda target: target.name)
    _validate_targets(repo_root, targets)
    return tuple(targets)


def _java_target(
    name: str, project: Path, binary: str, *, lite: bool = False
) -> ImageTarget:
    return ImageTarget(
        name=name,
        flavors=("native",) if lite else ("jvm", "native"),
        dockerfile=project / "Dockerfile",
        context=project,
        catalog_project=project,
        native_build=NativeBuild(
            task="nativeCompile",
            binary=Path("build/native/nativeCompile") / binary,
            dockerfile=Path(__file__).with_name("Dockerfile.catalog"),
        ),
        prepare=(str(project / "gradlew"), "-p", str(project), "bootJar"),
    )


def _function_target(function: FunctionDefinition) -> ImageTarget:
    project = function.example_dir
    if project is None or function.standalone is None:
        raise ValueError(f"Expected a catalog implementation for {function.key}")
    prefix = "bash" if function.runtime == "exec" else function.runtime
    name = f"{prefix}-{function.family}"
    if function.runtime in {"java", "java-lite"}:
        lite = function.runtime == "java-lite"
        binary = function.family + ("-lite" if lite else "")
        return _java_target(name, project, binary, lite=lite)
    context = function.standalone.context
    prepare = project.parents[2] / "scripts/prepare.py"
    return ImageTarget(
        name=name,
        flavors=("default",),
        dockerfile=context / "Dockerfile",
        context=context,
        prepare=("python3", str(prepare), f"{function.family}/{project.name}"),
        handler=function.family if context != project else None,
    )


def _validate_targets(repo_root: Path, targets: Sequence[ImageTarget]) -> None:
    names = [target.name for target in targets]
    duplicates = sorted(name for name in set(names) if names.count(name) > 1)
    if duplicates:
        raise ValueError(f"duplicate image target: {', '.join(duplicates)}")
    required = {target.dockerfile for target in targets}
    required.update(
        target.native_build.dockerfile
        for target in targets
        if target.native_build is not None
    )
    missing = sorted(
        path.as_posix() for path in required if not (repo_root / path).is_file()
    )
    if missing:
        raise FileNotFoundError(f"missing image Dockerfile: {', '.join(missing)}")


def _select_targets(
    targets: tuple[ImageTarget, ...], selectors: Sequence[str]
) -> tuple[ImageTarget, ...]:
    if not selectors:
        return targets
    requested = frozenset(selectors)
    known = {target.name for target in targets}
    unknown = sorted(requested - known)
    if unknown:
        raise ValueError(f"unknown image target: {', '.join(unknown)}")
    return tuple(target for target in targets if target.name in requested)


def _cell(
    target: ImageTarget,
    architecture: ImageArchitecture,
    flavor: ImageFlavor,
    version_tag: str,
    registry: str,
) -> ImageCell:
    tag = (
        f"{version_tag}-{architecture}"
        if flavor == "default"
        else f"{version_tag}-{architecture}-{flavor}"
    )
    return ImageCell(
        target=target,
        architecture=architecture,
        flavor=flavor,
        tag=tag,
        image=f"{registry}/{target.name}:{tag}",
    )
