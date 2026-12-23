# Independent clone signature audit — 2026-12-23

The current post-import-cycle candidate introduces **zero new duplicate token-window
signatures** relative to `/tmp/nanolab-evolution-baseline-code`, using the frozen
50-token / minimum-five-line algorithm. This is a set comparison, not an inference
from falling aggregate line counts. A remaining sampler cancellation cleanup gap
is reproduced below. No additional TUI callback defect was found in the inspected
paths and focused tests. This is not a parity or whole-goal completion claim.

## Evidence and scope

- `scripts/evolution-clone-signature-audit.py`: standalone read-only scanner;
  emits JSON, extracts constants from the frozen tool without importing it.
- `clone-signature-audit-final.json`: historical result from the manifest-matched
  candidate before the import-cycle correction; all 368 final source hashes
  matched `final-source-sha256.json` before and after that scan.
- `clone-signature-audit-post-cycle.json`: latest scan, including complete baseline
  and current source hashes, metric-input hashes, complete duplicate signature
  sets, occurrence locations for moved/removed signatures, and scanner hash.
  Only `tasks/loadtest/autoscaling.py` and `tasks/loadtest/sampling.py` differ from
  the older frozen manifest. All current source hashes were stable during scanning.
  The scanner gained `--current` after the historical scan, so its recorded script
  hash differs between these two results.

The baseline contains 366 production files; the current candidate contains 368.
The baseline directory is the supplied comparison input; this audit fingerprints
its bytes but does not independently establish its Git provenance.

The archived baseline metric tool and current frozen tool have different byte
hashes, but identical full Python ASTs and identical extracted constants. Their
hashes match their respective saved metrics. No metric tool or threshold was
edited. Ignored tokens are ENCODING, ENDMARKER, NEWLINE, NL, INDENT, DEDENT, COMMENT.
Strings/docstrings remain significant. Each signature hashes the default JSON
encoding of 50 consecutive `type:string` tokens, with `ensure_ascii=True`.
Occurrences qualify only when their physical span is at least five lines. At
least two qualifying occurrences constitute a duplicate signature, including
same-file and overlapping occurrences. Duplicate lines are unions of token-bearing
lines within qualifying duplicate windows.

The initial scan reproduced every saved per-file token-line and duplicate-line
count, as well as both aggregate signature counts. The post-cycle scan reconciles
the baseline again and reports differences from the older final metrics explicitly:
autoscaling token lines 388 → 376; sampling token lines 89 → 100. Duplicate-line
counts are unchanged. Scanner self-checks cover exact window length, comment
invariance, changed token content, and the five-line eligibility boundary.

## Mechanical comparison

| Measurement | Baseline | Current |
| --- | ---: | ---: |
| Duplicate token-window signatures | 708 | 699 |
| Duplicate lines | 1,015 | 980 |
| Shared signatures | | 699 |
| Newly duplicate signatures | | **0** |
| Removed duplicate signatures | | 9 |
| Shared signatures whose per-file occurrence counts changed | | 9 |

Only three files change duplicate-line counts:

| Production path under `packages/nanolab/src/nanolab/` | Baseline | Current |
| --- | ---: | ---: |
| `tasks/loadtest/__init__.py` | 20 | 0 |
| `tasks/platform.py` | 5 | 17 |
| `tasks/validation/workflow.py` | 64 | 37 |

All nine shared signatures with changed file counts move one of their two
occurrences from validation workflow into platform. Baseline occurrences span
validation workflow lines 233–246 and 346–359; current occurrences span platform
799–810 and validation workflow 301–314. Representative full signature:
`19b2a7cae928d4d9d3576b341e25e75ab523b9c132a8680ed491ee08ab548ce9`.
The complete nine signatures and both sets of locations are in JSON
`shared_signature_file_changes`.

Platform also retains its original signature
`ca9df273ce47d7c2d91d4c826ec0d83c0fc7c5a23c7342a1dbe9fbb903039513`:
platform 710–714 / validation 166–170 in baseline, platform 715–719 / validation
164–168 currently. Thus platform's 17 lines are the existing five plus 12 lines
covered by moved signatures, not newly introduced duplicate token content.
There are no increased global occurrence counts among the retained signatures:
the other 690 signatures retain their per-file counts.

The nine removed signatures originate in loadtest `__init__.py` windows within
571–590. Their exact token windows no longer occur anywhere in current production,
even without the minimum-five-line filter (`final_all_spans` is empty for each).
These overlapping windows are not nine independent semantic clone blocks. The
finding is limited to this exact-token algorithm; it does not exclude semantic
similarity, shorter clones, or future changes.

## Sampler finding: cancellation before Python thread identity is published

**Remaining failure-contract gap, reproducible on the post-cycle candidate.**
`packages/nanolab/src/nanolab/tasks/loadtest/sampling.py:61` treats `ident is None`
as grounds to skip joining after `Thread.start()` raises. A native thread may
already exist while its Python bootstrap has not set `ident`. Cancellation while
`Thread.start()` waits for its startup event then takes this branch.

`resources.py:195` never receives the helper's return value, so the watcher's
`_thread` remains `None`. `SamplingGroup` has not acquired this failing sampler;
subsequent group cleanup cannot join it. Once bootstrap proceeds,
`resources.py:208` unconditionally performs its initial sample despite the stop
flag already being set. A sample can therefore run after startup raised and group
cleanup returned, potentially overlapping teardown of its external dependencies.

The existing parametrized test at
`packages/nanolab/tests/tasks/loadtest/test_sampling_lifecycle.py:237` injects
failure either before native launch or after the real `Thread.start()` has fully
returned. It does not exercise this intermediate state. The supplied 217-test,
64-statement/18-branch coverage evidence does not establish coverage of thread
interleavings. This finding is a remaining contract gap, not an assertion that the
import-cycle change introduced it. No production correction was made here.

A required follow-up is to preserve ownership/compensate native-launched workers
also before identity publication, while keeping genuine pre-launch failures
nonblocking and preserving the primary exception. Add a regression for this
interleaving before selecting a correction; checking `ident` alone is insufficient.

The following controlled CPython probe uses a real native worker, delays its
bootstrap, and injects cancellation into the parent's startup wait. It performs
no external I/O and releases/joins every probe worker in `finally`. It demonstrates
the state transition deterministically; it is not a frequency estimate for real
signals. Run with `env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 .venv/bin/python`:

```python
import threading
from types import SimpleNamespace
from unittest.mock import patch
from nanolab.tasks.loadtest.resources import ResourceWatcher
from nanolab.tasks.loadtest.sampling import SamplingGroup

release = threading.Event()
entered = threading.Event()
reads = []
workers = []
primary = KeyboardInterrupt("cancel after native launch, before Python bootstrap")
OriginalThread = threading.Thread


class DelayedBootstrapThread(OriginalThread):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.original_wait = self._started.wait

        def interrupted_wait(timeout=None):
            assert entered.wait(2)
            raise primary

        self._started.wait = interrupted_wait
        workers.append(self)

    def _bootstrap_inner(self):
        entered.set()
        release.wait(2)
        super()._bootstrap_inner()


watcher = ResourceWatcher(
    SimpleNamespace(
        read=lambda elapsed: reads.append(elapsed) or (), timeout_seconds=0
    ),
    poll_interval_seconds=60,
)
group = SamplingGroup((watcher,))
try:
    with patch(
        "nanolab.tasks.loadtest.sampling.threading.Thread", DelayedBootstrapThread
    ):
        try:
            group.start()
        except KeyboardInterrupt as error:
            assert error is primary
    group.stop()
    worker = workers[0]
    print(
        "After cancellation: bootstrap entered=",
        entered.is_set(),
        "ident=",
        worker.ident,
        "watcher thread=",
        watcher._thread,
        "stop=",
        watcher._stop.is_set(),
        "reads=",
        len(reads),
    )
finally:
    for worker in workers:
        worker._started.wait = worker.original_wait
    release.set()
    for worker in workers:
        assert worker.original_wait(2)
        worker.join(timeout=2)
        assert not worker.is_alive()
print("Reads after group.start raised and group.stop returned:", len(reads))
print("All probe workers joined; no external I/O")
```

Observed on both the manifest-matched and post-cycle candidate:

```text
After cancellation: bootstrap entered= True ident= None watcher thread= None stop= True reads= 0
Reads after group.start raised and group.stop returned: 1
All probe workers joined; no external I/O
```

## TUI callback sanity review and focused validation

`runner/__init__.py:539` publishes `TaskDefinition` records from the actual workflow
compiled with the same selection immediately before execution. The optional
callback is forwarded by `run_and_record`; app execution starts without preview
rows and supplies `sink.set_plan`. `tui/workflow.py:270` adds runtime rows while
retaining provisioning rows/logs; the aggregator resolves IDs, not matching titles.
`workflow_controller.py:35` avoids assigning an already-reported failure to a
pending task; finishing marks unexecuted rows skipped.

The real two-build UUID boundary test verifies different preview/runtime IDs,
pending future rows before execution, retained provisioning logs, and skipped
unexecuted rows after failure. The selected-plan callback test verifies callback
ordering before task acquisition and provisioning unwind when the callback raises.
Both success/failure parameter sets pass. No additional concrete callback defect
was established by this inspection; this is not exhaustive runtime validation.

Independent latest focused run: **24 passed in 0.46s**:

```sh
env -u NANOFAAS_ROOT PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider -q \
  packages/nanolab/tests/tasks/loadtest/test_sampling_lifecycle.py \
  packages/nanolab/tests/test_tui_app.py::test_live_dashboard_seeds_actual_runner_plan_before_execution \
  packages/nanolab/tests/test_tui_app.py::test_runner_plan_callback_uses_selection_before_tasks_and_unwinds_on_error
```

Scanner replay (stdout only; use a new destination if retaining historical evidence):

```sh
env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/evolution-clone-signature-audit.py --current
.venv/bin/ruff check scripts/evolution-clone-signature-audit.py
.venv/bin/ruff format --check scripts/evolution-clone-signature-audit.py
```

Ruff check and formatting pass. The coordinator's 6,971 pure / 437 source test
results and 217-component/coverage result were not rerun or independently certified
by this audit. No production, frozen metric tool, thresholds, or prior reports
were edited; this audit adds only its uniquely named script and evidence files.
