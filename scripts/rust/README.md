# Local Rust measurements

Run these source-checkout tools from the NanoLab root on Linux with Python
3.12+, readable /proc and free loopback ports. Use trusted binaries and a
clean environment without inherited NANOFAAS_* overrides.

## Footprint and load

Build the release artifact in a clean Rust control-plane checkout or use an
existing artifact with its matching manifest.

```bash
rust=/absolute/path/to/nanofaas-control-plane-rust
(cd "$rust" && cargo run -p xtask --locked -- build --preset core --verify --profile release --output artifacts/core)
artifact="$rust/artifacts/core"
out=$(mktemp -d)
echo "$out"
python3 scripts/rust/measure_local.py --smoke \
  --binary "$artifact/nanofaas-control-plane" \
  --manifest "$artifact/artifact-manifest.json" --output "$out"
```

The smoke protocol checks the setup with shortened timings. Use a new empty
directory and omit `--smoke` for nominal measurements. Keep `report.json`,
`raw-samples.json` and `raw-load-results.json` together. The report hashes
both the driver and `measure_support.py`, which handles sampling, bounded
load and artifact validation. These two files run independently of Rust probes.

## Specialized drivers

The other drivers import version-specific process and API fixtures. Pin the
trusted Rust checkout to `287b56d0ef98bcd282783a99b0ffd15917e471d7` or a compatible
revision. Record both checkout revisions with the results. For example, inspect
the timer options with the following command and use the same path for each driver.

```bash
PYTHONPATH="$rust/scripts" python3 scripts/rust/measure_timer_profiles_local.py --help
```

| Driver | Arguments and requirements |
| --- | --- |
| `measure_catalog_mutations.py` | `BASELINE CANDIDATE` compares catalog mutations in alternating trial order. |
| `measure_concurrency_profiles_local.py` | `--binary PATH --composition both` requires both queues, concurrency control and forecasting. |
| `measure_timer_profiles_local.py` | `--binary PATH --composition core` measures timer profiles on the core artifact. |
| `measure_sync_queue_local.py` | `BINARY` requires both queues. |
| `check_sdk_python_keyed_load_local.py` | `--artifact DIR --python PATH --sdk-root PATH` exercises keyed retries with the release core, the Rust checkout's Python fixture, a Python environment with uvicorn and the Python SDK directory containing src. |

## Ownership and checks

The six measure_*.py files and the keyed SDK workload moved from Rust revision
`fee50d3b3ff783bf4e87e5fd5ceba898d73000f9`. Rust retains correctness probes,
historical evidence and `measure_rust_coverage.sh` for code coverage.

Run `python3 -m unittest discover -s scripts/rust/tests` on Linux. These tests
use local fixtures without a Rust checkout and do not qualify performance.
