# NanoFaaS revisions behind the October–November experiments

NanoLab runs whichever NanoFaaS checkout `NANOFAAS_ROOT` names, so a result is
only meaningful together with that revision. This page collects the revisions
the October–November 2026 work used, as far as this repository and the local
run evidence record them. Every row names its source; nothing here is inferred.

## Where a run records its revision

Each run writes the revision it built, independently of this page:

- comparison runs (Experiment 01/02): `identity.nanofaas.revision` and each
  publication's `source.revision` in `comparison-manifest.json`;
- one-shot runs: `source.revision` of the built distribution in the
  observation, and `sourceCommit` in calibration profiles;
- every `nanolab run`: the checkout's provenance in `run-metadata.json`.

## Queue observation category

One-shot queue logging reads `QueueObservation` from the runtime. Its location
changed twice, and NanoLab now reads it from the checkout it runs (see
[one-shot-logging.md](https://github.com/Nanofaas/nanofaas-edgelab/blob/main/docs/one-shot-logging.md)):

| NanoFaaS revisions | `QueueObservation` |
| --- | --- |
| before `c0d15e3d` (2026-10-29) | absent: queue timings cannot be collected |
| `c0d15e3d` (2026-10-29) to before `01f9e85e` | `it.unimib.datai.nanofaas.execution` |
| `01f9e85e` (2026-12-13) and later | `it.unimib.datai.nanofaas.scheduler` |

Checked on GitHub against the tree of each revision below.

## CI pin

The revision `.github/actions/setup-workspace/action.yml` pinned, from git
history. NanoLab's checkout contracts ran against it while it was current.

| Pinned on | NanoFaaS revision | Revision date | Queue category |
| --- | --- | --- | --- |
| 2026-10-09 | `6570aaf0c2287201013bd09406c2d7905c2666c5` | 2026-09-29 | absent |
| 2026-10-15 | `79a0b21a804cd3ec9466b4ed9fe6a6cba64855ba` | 2026-10-13 | absent |
| 2026-10-24 | `550d8f7a3379e5441fe90afb8ade3cf345aadbac` | 2026-10-24 | absent |
| 2026-10-24 | `e8c08d444e19e478e80ec1f782fee7b8c0704a97` | 2026-10-23 | absent |
| 2026-10-25 | `3327c4aa723d743a07d6b5bcd4110d4c917bef84` | 2026-10-25 | absent |
| 2026-10-29 | `c0d15e3d1c132ee9691f4d3dd34b9b611b92cedd` | 2026-10-29 | execution |
| 2026-11-02 | `ae8406cbc7f417862c49b45cf50abd7f53c1b06b` | 2026-11-01 | execution |
| 2026-11-03 | `401391a0d39f84364570a17044dc4d8b0db23596` | 2026-11-03 | execution |
| 2026-11-11 | `9cb4b94ceb1817db6f7645baeb7b0170060e60e2` | 2026-11-06 | execution |

`9cb4b94c` is still the pin as of 2026-12-15.

## Workbench collection

The one-shot workflows also run the `nanofaas.workbench` collection, which did
not exist before 2026-11-09. nanolab's pin in
`tasks/infra/ansible_assets/requirements.yml` (since the split, EdgeLab's
`assets/ansible/requirements.yml`), from git history:

| Pinned on | Workbench |
| --- | --- |
| 2026-11-09 | `v0.1.0` |
| 2026-11-10 | `v0.1.1`, then `v0.2.0`, then `v0.3.0` |
| 2026-11-11 | `v0.4.0` |
| 2026-12-15 | `v0.4.1` by commit `e5462157c6d1c977a509ee13e83d0c42fc6293bd` |

Until 2026-12-15 the pin was a tag, which can be moved; since then it is a
commit, and each one-shot run records it with the supervisor image digest in
`workbench/collection.json`.

## Experiments

| Work | Date | NanoFaaS revision | Queue category | Source |
| --- | --- | --- | --- | --- |
| One-shot Multipass validation | 2026-10-09 | `b1aa7f65c7ed0a70c2b94f37092fe62b7e877934` | absent | [one-shot-multipass/README.md](testing/one-shot-multipass/README.md) |
| One-shot B6 public CLI | 2026-10-09 | `3958d488a46bf608f749d9c1f673c984447c08a7` | absent | [b6-public-cli/README.md](testing/one-shot-multipass/b6-public-cli/README.md) |
| Experiment 01 payload-fix runs | 2026-10-27 | `cbf3c3ec26672113aa45d2d3c91a43cfabc56b6a` | absent | 2 local run manifests (`runs/experiment-01-payload-fix-*`) |
| Experiment 02 smoke, bootstrap and pilot runs | 2026-10-28 to 2026-10-29 | `3327c4aa723d743a07d6b5bcd4110d4c917bef84` | absent | 19 local run manifests (`runs/experiment-02-*`) |
| Module-cost verification | 2026-11-01 | `b1cb1608f414df87fb039783aa8ecd6715b7db8e` | execution | [module-cost-verification.md](module-cost-verification.md) |
| B4 offload source contract | 2026-11-01 | `b1cb1608f414df87fb039783aa8ecd6715b7db8e` | execution | [b4-offload/README.md](testing/b4-offload/README.md) |
| B4 offload pilot launch | 2026-11-02 | `ae8406cbc7f417862c49b45cf50abd7f53c1b06b` | execution | [launch-2026-11-02.md](testing/b4-offload/launch-2026-11-02.md) |
| OpenTofu/Terraform stack | 2026-11-10 | `401391a0d39f84364570a17044dc4d8b0db23596` | execution | [2026-11-10-terraform-stack/README.md](testing/2026-11-10-terraform-stack/README.md) |

The local run manifests are in the operator's workspace (`runs/` is not
versioned); the revisions above are copied from their
`identity.nanofaas.revision`.

Other October–November dossiers, including the one-shot runs across the DGX
Sparks and Azure (PR #82), do not name a NanoFaaS revision in this repository.
Their revision is the one recorded in their own run evidence, listed above
under "Where a run records its revision". Add a row here when one is read
from that evidence.
