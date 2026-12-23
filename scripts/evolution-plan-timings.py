#!/usr/bin/env python3
"""Measure the three pilot CLI plans with the frozen repetition protocol.

This retrospectively measures the archived initial package and the candidate,
not a claim that performance was captured before editing. Set NANOFAAS_ROOT to
the pinned platform and functions/SDK roots explicitly. No workflows execute.
"""

import argparse
import json
import math
import os
import statistics
import subprocess
import time
from pathlib import Path

PRESETS = (
    "deployment-lifecycle-container.yaml",
    "autoscaling-cycle-container.yaml",
    "deployment-lifecycle-k8s.yaml",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--cli", required=True, type=Path)
    args = parser.parse_args()
    result = {
        "retrospective_baseline": True,
        "warmups": 1,
        "repetitions": 7,
        "timing": "CLI process wall time; offline planning only",
        "rows": [],
    }
    for preset in PRESETS:
        row = {"preset": preset}
        for phase in ("baseline", "candidate"):
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            if phase == "baseline":
                env["PYTHONPATH"] = os.pathsep.join(
                    str(args.baseline / p)
                    for p in ("packages/nanolab/src", "packages/tui-toolkit/src")
                )
            samples = []
            for i in range(8):
                start = time.perf_counter()
                completed = subprocess.run(
                    [str(args.cli), "plan", preset, "--environment", "local.yaml"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                elapsed = time.perf_counter() - start
                if i:
                    samples.append(elapsed)
                assert completed.stdout.strip(), "Missing plan output"
            median = statistics.median(samples)
            row[phase] = {
                "seconds": samples,
                "median": median,
                "p95": sorted(samples)[math.ceil(0.95 * len(samples)) - 1],
                "relative_mad": statistics.median(abs(s - median) for s in samples)
                / median,
            }
        margin = max(0.10, 2 * row["baseline"]["relative_mad"])
        row["allowed_relative_regression"] = margin
        row["comparison"] = {
            key: row["candidate"][key] / row["baseline"][key] - 1
            for key in ("median", "p95")
        }
        row["status"] = (
            "PASS"
            if all(delta <= margin for delta in row["comparison"].values())
            else "FAIL"
        )
        result["rows"].append(row)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
