"""The load generator of experiment 02: experiment 01's calendar, any platform's door.

The script is experiment 01's own, `assets/k6/experiment-01.js`. What it sends,
when, and how a request joins its cohort are therefore experiment 01's; what
changes per platform is only where the request goes, with which headers, and
where the PNG is in the answer. That is the target, serialized beside
experiment 01's protocol in `EXPERIMENT_TARGET`.

The generator runs on the loadgen VM. Its event ledger is fetched whatever k6
does, including when it fails: a cell's requests are its evidence, and a
generator that crashed halfway still sent the first half.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from sonata_engine import TaskInputs
from sonata_tasks.execution.adapters import VmCommandTaskExecutor
from sonata_tasks.execution.models import CommandOptions
from sonata_tasks.k6 import K6Task
from sonata_tasks.k6_models import K6Config
from sonata_tasks.transfer import RemoteOperationResult

from nanolab.comparison.cells import (
    EVENTS,
    SUMMARY,
)
from nanolab.comparison.prepare import comparison_remote_command, comparison_transfer_to
from nanolab.config.experiment_01 import k6_protocol
from nanolab.config.experiment_02 import Experiment02Protocol
from nanolab.tasks.experiment_02.vm import Vm
from nanolab.tasks.loadtest import RunK6Task
from nanolab.tasks.loadtest.tasks import FetchVmResults

Extractor = Literal["nanofaas-envelope", "json-base64", "json-string-base64", "raw-png"]


@dataclass(frozen=True)
class K6Target:
    """Where requests go and where the PNG is in the answer.

    `nanofaas-envelope` is the control plane's invocation envelope;
    `json-base64` is a base64 PNG at `field` of a JSON object, or the whole JSON
    body when `field` is None; `raw-png` is the PNG as the response body.
    """

    url: str
    headers: Mapping[str, str]
    extractor: Extractor
    field: str | None = None
    # A header the script fills with each request's own ledger id, for targets
    # that admit one active execution per id.
    id_header: str | None = None


def generator_environment(
    protocol: Experiment02Protocol,
    *,
    payload: bytes,
    body: bytes,
    target: K6Target,
    secret_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the script's environment: the protocol, the exact body, the target.

    `payload` is the protocol's request; `body` is what this target is sent,
    the same request wrapped if the target needs it. The PNG size is read from
    the payload, since a wrapped body hides it.
    """
    target_values = {
        "url": target.url,
        # Secrets reach k6's environment only, never the evidence.
        "headers": {**target.headers, **(secret_headers or {})},
        "extractor": target.extractor,
        "field": target.field,
        "idHeader": target.id_header,
        "pngSha256": protocol.png_sha256,
    }
    return {
        "E01_PROTOCOL": k6_protocol(protocol, size=json.loads(payload)["size"]),
        "E01_PAYLOAD": body.decode("utf-8"),
        "EXPERIMENT_TARGET": json.dumps(
            target_values, sort_keys=True, separators=(",", ":")
        ),
    }


@dataclass(frozen=True)
class _Generator:
    """The loadgen as k6's runner, keeping k6's stderr beside its ledger."""

    vm: Vm
    stderr: Path

    def run_vm_command(
        self,
        argv: tuple[str, ...],
        *,
        env: dict[str, str],
        remote_dir: str | None,
        dry_run: bool,
    ) -> RemoteOperationResult:
        result = self.vm.provider.exec_argv(
            self.vm.request,
            argv,
            env=env or None,
            remote_dir=remote_dir,
            dry_run=dry_run,
        )
        self.stderr.write_text(result.stderr)
        return result


def run_generator(
    loadgen: Vm,
    *,
    script: Path,
    env: Mapping[str, str],
    remote_dir: PurePosixPath,
    local_dir: Path,
) -> None:
    """Run the calendar on the loadgen through the shared k6 run and evidence fetch.

    The ledger and summary are fetched whether k6 passed or failed. When k6
    failed, its error stands and a file that could not be fetched becomes a
    note: a missing summary is left missing, never replaced.
    """
    remote_script = remote_dir / script.name
    events = remote_dir / EVENTS
    summary = remote_dir / SUMMARY
    provider, request = loadgen.provider, loadgen.request
    _ = comparison_remote_command(provider, request, ("mkdir", "-p", str(remote_dir)))
    _ = comparison_remote_command(
        provider, request, ("rm", "-f", str(events), str(summary))
    )
    comparison_transfer_to(provider, request, script, remote_script)
    local_dir.mkdir(parents=True, exist_ok=True)
    runner = _Generator(loadgen, local_dir / "k6-stderr.txt")
    run_k6 = K6Task(
        K6Config(Path(str(remote_script)), Path(str(summary)), (), dict(env)),
        executor=VmCommandTaskExecutor(
            runner, target_key=f"experiment-02:{request.name or request.host}"
        ),
        role="loadgen",
        options=CommandOptions(env={"K6_CONSOLE_OUTPUT": str(events)}),
        require_pass=True,
    )
    _ = RunK6Task(
        run_k6=run_k6,
        evidence=tuple(
            FetchVmResults("", f"Fetch {path.name}", loadgen, str(path), local_dir)
            for path in (events, summary)
        ),
    ).run(TaskInputs.empty())
