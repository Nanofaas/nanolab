"""Transfer a captured recipe run and publish it inside an explicit stack VM."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tarfile
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from sonata_engine import Resource, TaskInputs
from sonata_tasks.vm.logged import run_remote_logged
from sonata_tasks.vm.ports import VmCommandProvider

from nanolab.tasks.recipes.profile import read_profile as _read_profile
from nanolab.tasks.recipes.workflow import (
    RecipeDistribution,
    read_distribution,
    recipe_command,
    require_object,
    require_validation_distribution,
    staged_helm_inputs,
)
from nanolab.tasks.resource_tasks import resource_of
from nanolab.tasks.vm.models import VmRequest, vm_remote_home
from nanolab.tasks.vm.runners import VmFileFetcher
from nanolab.workspace.recipe import RecipeRun, staged_source_identity


@dataclass(frozen=True, slots=True)
class RemoteRecipeRun:
    """The host evidence and owned source/output paths inside one VM."""

    local: RecipeRun
    root: PurePosixPath

    @property
    def source(self) -> PurePosixPath:
        """Return the VM source checkout path."""
        return self.root / "source"

    @property
    def recipe(self) -> PurePosixPath:
        """Return the VM profile path."""
        return self.root / "recipe.yaml"

    @property
    def output(self) -> PurePosixPath:
        """Return the VM distribution directory."""
        return self.root / "distribution"


def remote_recipe_root(request: VmRequest, tag: str) -> PurePosixPath:
    """Return the sole VM directory this run may create and later remove."""
    if not tag.startswith("recipe-") or not tag.removeprefix("recipe-").isalnum():
        raise ValueError("Invalid recipe run tag")
    return PurePosixPath(vm_remote_home(request)) / f"nanolab-{tag}"


def _remote(
    provider: VmCommandProvider,
    request: VmRequest,
    argv: tuple[str, ...],
    *,
    remote_dir: str | None = None,
) -> object:
    result = provider.exec_argv(
        request, argv, env=None, remote_dir=remote_dir, dry_run=False
    )
    code = getattr(result, "return_code", 0)
    if code != 0:
        raise RuntimeError(
            f"VM command failed ({code}): {argv[0]}: "
            f"{getattr(result, 'stderr', '') or getattr(result, 'stdout', '')}"
        )
    return result


def bundle_recipe_source(source: Path, destination: Path) -> None:
    """Archive staged inputs with self-contained Git metadata and no hooks or caches."""
    excluded = {
        ".gradle",
        "build",
        "__pycache__",
        ".git/hooks",
        ".git/logs",
        ".git/info",
        ".git/config",
        ".git/description",
        ".git/FETCH_HEAD",
        ".git/ORIG_HEAD",
    }

    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        name = info.name.removeprefix("source/")
        parts = name.split("/")
        if any(part in {".gradle", "build", "__pycache__"} for part in parts):
            return None
        if any(name == entry or name.startswith(entry + "/") for entry in excluded):
            return None
        if name == ".git/objects/info/alternates":
            return None
        return info

    with tarfile.open(destination, "w:gz") as archive:
        archive.add(source, arcname="source", filter=keep)
        config = (
            b"[core]\n\trepositoryformatversion = 0\n"
            b"\tbare = false\n\tfilemode = true\n"
        )
        metadata = tarfile.TarInfo("source/.git/config")
        metadata.size = len(config)
        metadata.mode = 0o644
        archive.addfile(metadata, io.BytesIO(config))


def remote_recipe_run_resource(
    *,
    run: Resource[RecipeRun],
    provider: VmCommandProvider,
    request: VmRequest,
    run_dir: Path,
    tag: str,
    requires: tuple[Resource[Any], ...] = (),
    evidence: tuple[tuple[str, Path], ...] = (),
) -> Resource[RemoteRecipeRun]:
    """Upload only the captured source and profile into an owned VM directory.

    The stage is extracted and verified aside, then moved into place, so an
    interrupted or repeated acquire never leaves a mixed tree. Releasing it
    deletes the directory; `evidence` names files the run writes there, which
    are fetched to the host first, also after a failure and under `--keep`.
    """

    def acquire(inputs: TaskInputs) -> RemoteRecipeRun:
        local = inputs.resource(run)
        root = remote_recipe_root(request, tag)
        remote = RemoteRecipeRun(local, root)
        run_dir.mkdir(parents=True, exist_ok=True)
        archive = run_dir / "source.tar.gz"
        bundle_recipe_source(local.source_dir, archive)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        recipe_digest = hashlib.sha256(local.recipe.read_bytes()).hexdigest()
        _remote(provider, request, ("mkdir", "-p", str(root)))
        for source, destination in (
            (archive, str(root / "source.tar.gz")),
            (local.recipe, str(remote.recipe)),
        ):
            result = provider.transfer_to(
                request, source=source, destination=destination
            )
            if getattr(result, "return_code", 0) != 0:
                raise RuntimeError(f"VM recipe transfer failed: {destination}")
        for path, expected in (
            (root / "source.tar.gz", digest),
            (remote.recipe, recipe_digest),
        ):
            result = _remote(provider, request, ("sha256sum", str(path)))
            if str(getattr(result, "stdout", "")).split()[0] != expected:
                raise RuntimeError(f"VM staged input hash differs: {path}")
        staging = root / ".staging"
        _remote(provider, request, ("rm", "-rf", "--", str(staging)))
        _remote(provider, request, ("mkdir", "-p", str(staging)))
        _remote(
            provider,
            request,
            ("tar", "-xzf", str(root / "source.tar.gz"), "-C", str(staging)),
        )
        identity = json.loads(
            (local.output_dir.parent / "recipe-inputs.json").read_text()
        )
        revision = _remote(
            provider,
            request,
            ("git", "rev-parse", "HEAD"),
            remote_dir=str(staging / "source"),
        )
        if str(getattr(revision, "stdout", "")).strip() != identity["revision"]:
            raise RuntimeError("VM staged revision differs from captured source")
        patch = _remote(
            provider,
            request,
            ("git", "diff", "HEAD", "--binary", "--no-ext-diff"),
            remote_dir=str(staging / "source"),
        )
        if (
            hashlib.sha256(str(getattr(patch, "stdout", "")).encode()).hexdigest()
            != identity["patchSha256"]
        ):
            raise RuntimeError("VM staged tracked changes differ from captured source")
        _remote(provider, request, ("rm", "-rf", "--", str(remote.source)))
        _remote(provider, request, ("mv", str(staging / "source"), str(remote.source)))
        return remote

    stage = resource_of(
        "Stage recipe in stack VM",
        acquire,
        lambda _inputs, remote: cleanup_remote_recipe_run(
            remote, provider=provider, request=request
        ),
        requires=(run, *requires),
    )
    if not evidence:
        return stage

    def fetch(_inputs: TaskInputs, remote: RemoteRecipeRun) -> None:
        fetcher = VmFileFetcher(provider, request)
        for name, destination in evidence:
            path = str(remote.root / name)
            present = provider.exec_argv(
                request, ("test", "-f", path), env=None, remote_dir=None, dry_run=False
            )
            # A run that failed before writing it leaves nothing to fetch.
            if getattr(present, "return_code", 0) == 0:
                fetcher.fetch_from(path, destination)

    return resource_of(
        "Fetch recipe evidence from stack VM",
        lambda inputs: inputs.resource(stage),
        fetch,
        requires=(stage,),
        always_release=True,
    )


def with_network_plugins(command: tuple[str, ...]) -> tuple[str, ...]:
    """Say where the VM's bootstrap put the CNI plugins the server looks for."""
    return (
        "env",
        "NANOFAAS_CONTAINERD_CNIPLUGINDIRECTORY=/usr/local/libexec/cni",
        *command,
    )


def rust_dependencies(
    recipe: Path, root: PurePosixPath, sources: dict[str, object] | None
) -> tuple[tuple[str, ...], ...]:
    """Fill a new machine's Cargo home: the Rust server is checked offline."""
    if sources is None:
        return ()
    control = require_object(_read_profile(recipe).get("controlPlane"), "controlPlane")
    if require_object(control.get("build"), "build").get("mode") != "rust":
        return ()
    pin = require_object(sources.get("rust"), "bom.yaml rust")
    checkout = str(root / "rust")
    fetch = ("cargo", "fetch", "--locked", "--manifest-path")
    return (
        # A repeated acquire finds the checkout of the one before it.
        ("rm", "-rf", "--", checkout),
        ("git", "clone", "--quiet", "--no-checkout", str(pin["git"]), checkout),
        ("git", "-C", checkout, "checkout", "--quiet", "--detach", str(pin["rev"])),
        (*fetch, f"{checkout}/Cargo.toml"),
        (*fetch, f"{checkout}/tools/architecture/Cargo.toml"),
    )


def remote_recipe_distribution_resource(
    *,
    run: Resource[RemoteRecipeRun],
    provider: VmCommandProvider,
    request: VmRequest,
    functions: tuple[tuple[str, str], ...],
    required_modules: frozenset[str],
    services: tuple[tuple[str, str], ...] = (),
    platform_sources: dict[str, object] | None = None,
    containerd_maven_repository: Path | None = None,
) -> Resource[RecipeDistribution]:
    """Publish in the VM, fetch evidence, then validate the host-side report."""

    def acquire(inputs: TaskInputs) -> RecipeDistribution:
        remote = inputs.resource(run)
        local = remote.local
        helm_inputs = staged_helm_inputs(local.source_dir, remote.source, remote.output)
        report = local.output_dir / "distribution.json"
        log = local.output_dir.parent / "gradle.log"
        remote_log = remote.root / "gradle.log"
        report.unlink(missing_ok=True)
        _remote(provider, request, ("mkdir", "-p", str(remote.output)))
        _remote(
            provider,
            request,
            ("rm", "-f", str(remote.output / "distribution.json")),
        )
        command = recipe_command(
            "publishRecipe",
            recipe=str(remote.recipe),
            output=str(remote.output),
            tag=local.tag,
            containerd_maven_repository=containerd_maven_repository,
        )
        if containerd_maven_repository is not None:
            command = with_network_plugins(command)
        try:
            run_remote_logged(
                provider,
                request,
                (
                    *rust_dependencies(local.recipe, remote.root, platform_sources),
                    command,
                ),
                remote_dir=remote.source,
                remote_log=remote_log,
                local_log=log,
            )
        except BaseException:
            with contextlib.suppress(Exception):
                VmFileFetcher(provider, request).fetch_from(
                    str(remote.output / "distribution.json"), report
                )
            raise
        VmFileFetcher(provider, request).fetch_from(
            str(remote.output / "distribution.json"), report
        )
        distribution = read_distribution(
            report,
            recipe=local.recipe,
            tag=local.tag,
            published=True,
            expected_source=staged_source_identity(local),
        )
        require_validation_distribution(
            distribution,
            functions=functions,
            services=services,
            platform_sources=platform_sources,
            required_modules=required_modules,
        )
        return replace(distribution, helm_inputs=helm_inputs)

    return resource_of(
        "Publish staged recipe in stack VM",
        acquire,
        lambda _inputs, _value: None,
        requires=(run,),
    )


def cleanup_remote_recipe_run(
    run: RemoteRecipeRun, *, provider: VmCommandProvider, request: VmRequest
) -> None:
    """Delete only this run's VM staging directory."""
    if run.root != remote_recipe_root(request, run.local.tag):
        raise ValueError("Remote recipe cleanup path does not match run")
    _remote(provider, request, ("rm", "-rf", "--", str(run.root)))
