"""Local packaged contracts and a qualification boundary after all releases."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from sonata_engine import Workflow
from sonata_tasks.execution.bindings import RoleBindings, RoleBoundCommandTaskExecutor
from sonata_tasks.execution.ports import CommandTaskExecutor

from nanolab.config.environment import EnvironmentConfig
from nanolab.config.scenario import ScenarioConfig
from nanolab.functions.catalog import catalog_root
from nanolab.functions.contracts import ContractCase, resolve_contract_matrix, same_json
from nanolab.tasks.resource_tasks import resource_of
from nanolab.tasks.validation.contract_resources import (
    contract_images_resource,
    contract_runtime_resource,
    host_architecture,
    verify_contract_cleanup,
)
from nanolab.tasks.validation.function_contracts import (
    FunctionContractsTask,
    check_contract_logs,
    validate_case_observation,
)
from nanolab.workspace.recipe import RecipeRun, stage_catalog

EXCLUSIONS = (
    "Other families, fixtures and service images have no approved independent corpus.",
    "Cross-architecture execution and watchdog FILE/HTTP supervision are excluded.",
    "QR qualification checks PNG structure and dimensions, not decoded QR text.",
    "Control-plane and CLI qualification are separate workflows.",
)


def _freeze_catalog(
    root: Path, scenario: Path, destination: Path, tag: str
) -> RecipeRun:
    """Capture the clean functions and SDK revisions in an isolated tree."""
    stage = stage_catalog(root, destination)
    profile = destination / "scenario.yaml"
    profile.write_bytes(scenario.read_bytes())
    return RecipeRun(stage, profile, destination / "distribution", tag)


def build_contract_plan(
    config: ScenarioConfig,
    bindings: RoleBindings,
    *,
    repo_root: Path,
    environment: EnvironmentConfig,
    run_dir: Path,
    scenario_path: Path,
) -> Workflow:
    """Construct the complete local graph without acquiring platform resources."""
    if config.workflow != "contract" or config.contract is None:
        raise ValueError("contract plan requires a contract scenario")
    if environment.provider != "local":
        raise ValueError("contract requires a local environment")
    tag = uuid4().hex
    selectors = tuple(config.functions)
    resolve_contract_matrix(
        repo_root, selectors, architecture=host_architecture(), tag=tag
    )
    executor = RoleBoundCommandTaskExecutor(bindings)
    catalog = catalog_root(repo_root)
    source = resource_of(
        "Stage contract catalog",
        lambda _: _freeze_catalog(catalog, scenario_path, run_dir / "inputs", tag),
        lambda _inputs, _value: None,
    )
    images = contract_images_resource(
        source,
        selectors=selectors,
        settings=config.contract,
        executor=executor,
        run_dir=run_dir,
        tag=tag,
    )
    runtime = contract_runtime_resource(
        settings=config.contract,
        executor=executor,
        run_dir=run_dir,
        tag=tag,
        requires=(images,),
    )
    workflow = Workflow(workflow_id="contract")
    workflow.add(
        FunctionContractsTask(
            source,
            images,
            runtime,
            selectors=selectors,
            settings=config.contract,
            executor=executor,
            run_dir=run_dir,
        ),
        requires=(source, images, runtime),
    )
    return workflow


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError(f"invalid contract receipt: {path}")
    return cast(dict[str, Any], value)


_Mode = Literal["sdk", "warm", "one-shot"]


@dataclass(frozen=True)
class _Expected:
    """One required case and the image it must have run on."""

    case: ContractCase
    mode: _Mode
    image_id: str


def _hashed(
    run_dir: Path, entry: dict[str, Any], *, escaped: str, changed: str
) -> Path:
    """Return the indexed file, inside the attempt and with the recorded bytes."""
    path = run_dir / entry["path"]
    if not path.resolve().is_relative_to(run_dir.resolve()):
        raise ValueError(escaped)
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
        raise ValueError(changed)
    return path


def _owned_identities(run_dir: Path, runtime: dict[str, Any]) -> dict[str, set[str]]:
    """Read which images, containers and networks this run owned."""
    owned = []
    for path in (run_dir / "ownership").glob("*.json"):
        item = _read(path)
        if item["identity"] is None:
            item["identity"] = _read(run_dir / "identity-bindings" / path.name)[
                "identity"
            ]
        if not item["identity"]:
            raise ValueError("contract resource identity missing")
        owned.append(item)
    identities = {
        kind: {item["identity"] for item in owned if item["kind"] == kind}
        for kind in ("image", "container", "network")
    }
    if not all(identities.values()):
        raise ValueError("contract ownership inventory incomplete")
    if runtime["capture_container"] not in identities["container"] or not any(
        item["kind"] == "network" and item["reference"] == runtime["network"]
        for item in owned
    ):
        raise ValueError("contract capture/network ownership missing")
    if _read(run_dir / "capture-image.json")["Id"] not in identities["image"]:
        raise ValueError("contract helper image ownership missing")
    return identities


def _audited_captures(run_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Return the final audit's callbacks by execution, each matching its raw bytes."""
    changed = "contract final audit identity changed"
    audit = _read(_hashed(run_dir, entry, escaped=changed, changed=changed))
    if audit["violations"] or any(
        audit.get(key) != 0 for key in ("activeCallbacks", "activeRequests")
    ):
        raise ValueError("contract final audit has violations or pending requests")
    captures: dict[str, Any] = {}
    for record in audit["records"]:
        raw_path = run_dir / "capture" / f"{record['sequence']:04d}.raw"
        raw = raw_path.read_bytes()
        if (
            hashlib.sha256(raw).hexdigest() != record["bodySha256"]
            or raw != base64.b64decode(record["bodyBase64"], validate=True)
            or _read(raw_path.with_suffix(".json"))
            != {k: v for k, v in record.items() if k != "bodyBase64"}
            or record["executionId"] in captures
        ):
            raise ValueError("contract capture evidence changed or duplicated")
        captures[record["executionId"]] = record
    return captures


def _expected_cases(
    run_dir: Path, matrix: dict[str, Any], images: set[str]
) -> dict[str, _Expected]:
    """Derive every required case from the frozen matrix and its images."""
    expected: dict[str, _Expected] = {}
    for cell_number, cell in enumerate(matrix["images"]):
        image = _read(run_dir / "images" / f"{cell_number:03d}.json")
        if image["cell"] != cell:
            raise ValueError("contract image matrix changed")
        image_id = image["image"]["Id"]
        if image_id not in images:
            raise ValueError("contract image ownership missing")
        name = cell["target"]["name"]
        family = next(f for f in matrix["cases"] if name.endswith("-" + f))
        modes: tuple[_Mode, ...] = (
            ("warm", "one-shot") if name.startswith("bash-") else ("sdk",)
        )
        for mode in modes:
            for number, value in enumerate(matrix["cases"][family]):
                identifier = f"{name}-{cell['flavor']}/{mode}/{number:03d}"
                if identifier in expected:
                    raise ValueError("duplicate required contract case")
                expected[identifier] = _Expected(ContractCase(**value), mode, image_id)
    return expected


def _count_cases(
    expected: dict[str, _Expected], index: dict[str, Any]
) -> dict[str, int]:
    """Count the required calls; the index must have expected the same ones."""
    one_shot = sum(entry.mode == "one-shot" for entry in expected.values())
    counts = {
        "http": len(expected) - one_shot,
        "oneShot": one_shot,
        "callbacks": one_shot,
    }
    if not expected or any(
        index.get(f"expected{key[0].upper()}{key[1:]}") != count
        for key, count in counts.items()
    ):
        raise ValueError("contract derived counts disagree")
    return counts


def _verify_receipt(path: Path, receipt: dict[str, Any], expected: _Expected) -> None:
    """Replay one stored case against its frozen oracle."""
    if receipt.get("imageId") != expected.image_id:
        raise ValueError("contract artifact image identity changed")
    if (
        receipt.get("status") != "passed"
        or receipt.get("error") is not None
        or not same_json(receipt["case"], asdict(expected.case))
    ):
        raise ValueError("contract case receipt did not pass frozen oracle")
    execution, http = receipt["executionId"], receipt["http"]
    if http is not None and (
        http.get("executionId") != execution
        or (path.parent / "response.raw").read_bytes()
        != base64.b64decode(http["bodyBase64"], validate=True)
    ):
        raise ValueError("contract raw response identity changed")
    if any(cb.get("executionId") != execution for cb in receipt["callbacks"]):
        raise ValueError("contract callback execution identity changed")
    validate_case_observation(
        expected.case,
        mode=expected.mode,
        http=http,
        callbacks=tuple(receipt["callbacks"]),
        exit_code=receipt["exitCode"],
    )


def _verify_container(
    run_dir: Path, receipt: dict[str, Any], containers: set[str], log_bytes: int
) -> None:
    """Require the case's container to be owned, on its image and quiet enough."""
    container_id = receipt["containerId"]
    if container_id not in containers:
        raise ValueError("contract artifact container ownership missing")
    container = _read(run_dir / "containers" / f"{container_id}.json")
    if container["Id"] != container_id or container["Image"] != receipt["imageId"]:
        raise ValueError("contract artifact container evidence changed")
    check_contract_logs(
        (run_dir / "container-logs" / f"{container_id}.log").read_bytes(),
        limit=log_bytes,
    )


def _verify_receipts(
    run_dir: Path,
    index: dict[str, Any],
    expected: dict[str, _Expected],
    containers: set[str],
    captures: dict[str, Any],
    log_bytes: int,
) -> None:
    """Require each expected case exactly once, with its own execution and callback."""
    observed, executions = set(), set()
    for item in index["cases"]:
        path = _hashed(
            run_dir,
            item,
            escaped="contract receipt escapes attempt",
            changed="contract receipt hash changed",
        )
        receipt = _read(path)
        identifier = receipt["id"]
        if identifier not in expected or identifier in observed:
            raise ValueError("unexpected or duplicate contract receipt")
        execution = receipt["executionId"]
        if not execution or execution in executions:
            raise ValueError("duplicate contract execution identity")
        _verify_receipt(path, receipt, expected[identifier])
        observed.add(identifier)
        executions.add(execution)
        _verify_container(run_dir, receipt, containers, log_bytes)
        actual = captures.pop(execution, None)
        if receipt["callbacks"] != ([] if actual is None else [actual]):
            raise ValueError("contract final callback audit disagrees with case")
    if observed != expected.keys():
        raise ValueError("contract case matrix incomplete")


def finalize_contract_run(run_dir: Path, *, executor: CommandTaskExecutor) -> Path:
    """Revalidate complete immutable cases, then independently prove cleanup."""
    marker = run_dir / "qualification.json"
    if marker.exists():
        raise FileExistsError(marker)
    matrix = _read(run_dir / "matrix.json")
    index = _read(run_dir / "case-index.json")
    if index.get("status") != "passed" or index.get("audited") is not True:
        raise ValueError("contract final audit did not pass")
    identities = _owned_identities(run_dir, index["runtime"])
    captures = _audited_captures(run_dir, index["finalAudit"])
    log_bytes = _read(run_dir / "contract-settings.json")["log_bytes"]
    check_contract_logs((run_dir / "capture.log").read_bytes(), limit=log_bytes)
    expected = _expected_cases(run_dir, matrix, identities["image"])
    counts = _count_cases(expected, index)
    _verify_receipts(
        run_dir, index, expected, identities["container"], captures, log_bytes
    )
    startup = index["startupExecutionId"]
    if (
        not isinstance(startup, str)
        or not startup.startswith("probe-")
        or (set(captures) != {startup})
    ):
        raise ValueError("contract startup audit or unexpected callback")
    verify_contract_cleanup(run_dir, executor)
    inventory = json.loads((run_dir / "owned-resources.json").read_bytes())
    qualification = {
        "schemaVersion": 1,
        "source": matrix["source"],
        "corpusHashes": matrix["corpusHashes"],
        "subset": matrix["subset"],
        "images": matrix["images"],
        "exclusions": EXCLUSIONS,
        "counts": counts,
        "receipts": index["cases"],
        "cleanupVerified": True,
        "finalAudit": index["finalAudit"],
        "ownedResources": inventory,
    }
    # Hard-link a complete same-filesystem file: atomic publication, no replacement.
    with tempfile.NamedTemporaryFile(dir=run_dir, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(qualification, indent=2, sort_keys=True).encode())
    try:
        os.link(temporary, marker)
    finally:
        temporary.unlink()
    return marker
