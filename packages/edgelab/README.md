# EdgeLab

One-shot offloading experiments on NanoFaaS edge and cloud nodes: calibration,
timing qualification, comparisons and observations. NanoLab provisions the
machines and deploys NanoFaaS; EdgeLab imports it only through `nanolab.api`.

```bash
export NANOFAAS_ROOT=/path/to/nanofaas
edgelab plan one-shot-calibration.yaml --environment multipass-one-shot.yaml.example
edgelab run one-shot-calibration.yaml --environment multipass-one-shot.yaml.example
```

`edgelab` alone lists every command. Scenario and environment names are looked up
as given, then in `NANOLAB_WORKSPACE`, then among the presets of the package.
Results go to `NANOLAB_WORKSPACE/runs` (the current directory by default) or to
`--run-dir`. `edgelab observe run` always executes the code saved in the freeze.

Every run is supervised: when a machine, a control plane or the log collection
stops, the run ends at once and releases what it acquired. The run directory holds `status.json`
(current state, then outcome and cause) and `supervision.jsonl` (every event).
`--display console|tui|json|none` chooses what the terminal shows, and
`--archive DIR` copies the finished run to a new directory and verifies it.

## Watching a run

```bash
edgelab web --cpus 0
```

opens a read-only page on `http://127.0.0.1:8765/` over the runs in
`NANOLAB_WORKSPACE/runs` (`--root` and `--port` change both): state, planned
traffic, requests, nodes, logs and a comparison of up to three runs. It starts
and stops independently of the experiments and cannot act on them.

The page answers only on the operator host. From another computer, open a tunnel
and then the same address:

```bash
ssh -L 8765:127.0.0.1:8765 <operator>
```

Give `--cpus` one CPU that neither the generator nor the virtual machines use, and
keep the browser on another computer while an experiment is measured.
Counts shown during a run are provisional; the final ones come from its report.

See [the workflows](docs/one-shot-workflows.md) and [their logs](docs/one-shot-logging.md).

## Requirements

One-shot runs (calibration, qualification, experiment, observation) deploy the
`nanofaas.workbench` collection on the operator host and every node, and need
there:

- ansible-core 2.20.x and requests, installed with EdgeLab in the same Python
  environment. `uv sync --locked --all-packages --all-groups` reproduces the
  workspace versions; no separate global Ansible installation is required.
- Docker reachable by the operator user;
- git and network access for the first `ansible-galaxy` install of the
  collection into the workspace;
- free operator ports 9090 (Prometheus), 8099 (supervisor), 9100
  (node-exporter), 8089 (cAdvisor) and the Loki port (the scenario's logging
  endpoint port, or the environment's `logging.port` on multi-site runs).

A preflight checks tools, collection installation and ports before creating the
run's VMs. Ports are checked again before the first Workbench member deploys.
One-shot guests install runtime packages only; compilation runs on the operator.

An experiment is identified by EdgeLab's files and the versions of NanoLab and
Sonata it runs on. An editable installation, such as this workspace, is a
development one: it can observe and run workflow validations, but
`one-shot-qualification` and every stage of a `scientific-experiment`, its
calibration included, refuse to start. Build the wheels (`uv build
--all-packages`) and install the three together in a new environment, then run
all the stages from there. Install NanoLab from its wheel, never by name: the
`nanolab` on PyPI is an unrelated project.

## Evidence

Workbench collected evidence uses stable inventory aliases:
`workbench/localhost/<instance>/...` for operator snapshots and
`workbench/<node-key>/<instance>/...` for VM collector metrics and archives.
Node keys remain distinct even when sites reuse private IP addresses. Readers
of new runs require this format; historical archives are not rewritten.
