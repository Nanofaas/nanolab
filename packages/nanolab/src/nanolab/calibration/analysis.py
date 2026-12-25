"""Fit only training runs; score independent validation runs without extrapolation."""

import json
import math
import statistics as st
from collections import defaultdict
from itertools import pairwise
from pathlib import Path


def interpolate(points: list[tuple[float, float]], x: float) -> float:
    """Linearly interpolate empirical configuration profiles inside their domain."""
    grouped = defaultdict(list)
    for a, b in points:
        grouped[a].append(b)
    ordered = sorted((a, st.mean(bs)) for a, bs in grouped.items())
    if not ordered or not ordered[0][0] <= x <= ordered[-1][0]:
        raise ValueError("load outside the measured training envelope")
    for a, b in ordered:
        if x == a:
            return b
    for (a, b), (c, d) in pairwise(ordered):
        if a < x < c:
            return b + (d - b) * (x - a) / (c - a)
    raise ValueError("no interpolation interval")


def affine_fit(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Fit M0 + M1*N with nonnegative coefficients; reject unidentified slope."""
    xs, ys = zip(*points, strict=True)
    mx, my = st.mean(xs), st.mean(ys)
    variance = sum((x - mx) ** 2 for x in xs)
    if variance <= 1e-12:
        raise ValueError("memory slope is not identifiable")
    slope = sum((x - mx) * (y - my) for x, y in points) / variance
    intercept = my - slope * mx
    if slope < 0:
        return max(my, 0), 0.0
    if intercept < 0:
        return 0.0, max(0, sum(x * y for x, y in points) / sum(x * x for x in xs))
    return intercept, slope


def stability(before: dict, after: dict, tolerance: float) -> dict:
    """Test per-vCPU dispersion and before/after drift, without inferring P/E type."""
    checks = {}
    for cpu in before.keys() | after.keys():
        a, b = before.get(cpu, []), after.get(cpu, [])
        usable = (
            len(a) >= 3
            and len(b) >= 3
            and all(math.isfinite(v) and v > 0 for v in a + b)
        )
        if usable:
            cv = max(st.stdev(a) / st.mean(a), st.stdev(b) / st.mean(b))
            drift = abs(st.median(b) / st.median(a) - 1)
            checks[str(cpu)] = {
                "cv": cv,
                "relative_drift": drift,
                "valid": max(cv, drift) <= tolerance,
            }
        else:
            checks[str(cpu)] = {"valid": False, "reason": "missing or invalid samples"}
    return {
        "valid": bool(checks) and all(c["valid"] for c in checks.values()),
        "cpus": checks,
        "tolerance": tolerance,
    }


def errors(pairs: list[tuple[float, float]]) -> dict:
    """Return absolute errors in the metric's original units, with signed bias."""
    if not pairs:
        return {"n": 0}
    differences = [prediction - observed for prediction, observed in pairs]
    return {
        "n": len(pairs),
        "mae": st.mean(map(abs, differences)),
        "rmse": math.sqrt(st.mean(x * x for x in differences)),
        "bias": st.mean(differences),
        "max_abs": max(map(abs, differences)),
    }


def lifecycle_summary(rows: list[dict]) -> list[dict]:
    """Preserve dismissal bounds and integrate footprint over sampled idle time only."""
    results = []
    for row in rows:
        samples = row["samples"]
        memory_area = sum(
            (b["elapsed_s"] - a["elapsed_s"])
            * (int(a["memory.current"]) + int(b["memory.current"]))
            / (2 * 2**20)
            for a, b in pairwise(samples)
        )
        cpu = [
            float(
                dict(line.split() for line in p["cpu.stat"].splitlines())["usage_usec"]
            )
            / 1e6
            for p in samples
        ]
        lo, hi = row["idle_lower_bound_s"], row["idle_upper_bound_s"]
        results.append(
            {
                "workload": row["workload"],
                "cold_response_ms": row["cold"]["response_ms"],
                "warm_response_ms": row["warm"]["response_ms"],
                "image_cached": True,
                "idle_dismissal_bounds_s": [lo, hi],
                "idle_origin": row.get(
                    "idle_origin", "last successful client response"
                ),
                "right_censored": row["right_censored"],
                "cpu_budget_core_s_bounds": [
                    row["quota"] * lo,
                    row["quota"] * hi if hi is not None else None,
                ],
                "idle_memory_mib_s_observed": memory_area if len(samples) > 1 else None,
                "idle_cpu_s_observed": cpu[-1] - cpu[0] if len(cpu) > 1 else None,
                "observed_idle_window_s": [
                    samples[0]["elapsed_s"],
                    samples[-1]["elapsed_s"],
                ]
                if samples
                else None,
            }
        )
    return results


def guest_utilization(before: str, after: str, cpus: list[int]) -> float:
    """Return the busiest selected guest core's mean busy fraction in this phase."""

    def counters(text):
        return {
            line.split()[0]: list(map(int, line.split()[1:9]))
            for line in text.splitlines()
            if line.startswith("cpu")
        }

    a, b = counters(before), counters(after)
    fractions = []
    for cpu in cpus:
        start, end = a[f"cpu{cpu}"], b[f"cpu{cpu}"]
        elapsed = sum(end) - sum(start)
        if elapsed <= 0:
            raise ValueError("missing positive guest CPU observation window")
        idle = end[3] + end[4] - start[3] - start[4]
        fractions.append(1 - idle / elapsed)
    return max(fractions)


_METRICS = (
    "service_mean_ms",
    "service_p25_ms",
    "service_p50_ms",
    "service_p95_ms",
    "response_mean_ms",
    "response_p95_ms",
    "queue_mean_ms",
    "congestion_ms",
    "slo_violation_fraction",
)


def _guest_pressure(run_dir: Path, rows: list[dict], config: dict) -> list[dict]:
    """Measure the platform and I/O cores; invalidate the runs that saturated them."""
    infrastructure = []
    for row in rows:
        sample_path = run_dir / row["run"] / "samples.json"
        if not sample_path.exists():
            continue
        sample = json.loads(sample_path.read_text())
        before, after = sample["before"]["guest_stat"], sample["after"]["guest_stat"]
        platform_busy = guest_utilization(before, after, config["platform_cpus"])
        io_busy = guest_utilization(before, after, config["io_cpus"])
        infrastructure.append(
            {
                "run": row["run"],
                "platform_busiest_core_fraction": platform_busy,
                "io_busiest_core_fraction": io_busy,
            }
        )
        if max(platform_busy, io_busy) >= 0.8:
            row["invalid_reasons"].append("platform or I/O guest CPU pressure")
    return infrastructure


def _cell(row: dict) -> tuple:
    return row["workload"], row["concurrency"], row["quota"]


def _score(training: list[dict], validation: list[dict]) -> tuple[dict, list[dict]]:
    """Predict each held-out run from the training points of its own cell."""
    profiles = {}
    scored = []
    for row in training:
        key = "{}/c{}/s{}".format(*_cell(row))
        profiles.setdefault(key, []).append(
            {"rate": row["offered_rps"], **{m: row[m] for m in _METRICS}}
        )
    for row in validation:
        key = "{}/c{}/s{}".format(*_cell(row))
        points = profiles.get(key, [])
        try:
            prediction = {
                m: interpolate([(p["rate"], p[m]) for p in points], row["offered_rps"])
                for m in _METRICS
            }
        except ValueError as error:
            scored.append({"run": row["run"], "excluded": str(error)})
            continue
        scored.append(
            {
                "run": row["run"],
                "key": key,
                "predicted": prediction,
                "observed": {m: row[m] for m in _METRICS},
            }
        )
    return profiles, scored


def _fit_resources(train: list[dict], test: list[dict]) -> dict:
    """Fit one workload's CPU demand and memory, with their held-out errors."""
    if not train:
        return {"unidentified": "no valid training runs"}
    cpu = st.median(r["cpu_s_per_request"] for r in train)
    result = {
        "cpu_s_per_request": cpu,
        "cpu_error_s": errors([(cpu, r["cpu_s_per_request"]) for r in test]),
    }
    try:
        m0, m1 = affine_fit(
            [(r["max_active"], r["memory_peak_mib"]) for r in train]
            + [(0, r["idle_memory_mib"]) for r in train]
        )
        result.update(
            memory_base_mib=m0,
            memory_per_active_mib=m1,
            memory_error_mib=errors(
                [(m0 + m1 * r["max_active"], r["memory_peak_mib"]) for r in test]
            ),
        )
    except ValueError as error:
        result["memory_unidentified"] = str(error)
    return result


def _coverage(
    config: dict,
    rows: list[dict],
    training: list[dict],
    validation: list[dict],
    scored: list[dict],
) -> tuple[dict, bool]:
    """Compare the valid runs with the planned grid."""
    expected_cells = {
        (w, c, q)
        for w in config["workloads"]
        for c in config.get("concurrency", sorted({r["concurrency"] for r in rows}))
        for q in config.get("quotas", sorted({r["quota"] for r in rows}))
    }
    scored_ids = {r["run"] for r in scored if "predicted" in r}
    scored_cells = {_cell(r) for r in validation if r["run"] in scored_ids}
    missing_cells = sorted(expected_cells - scored_cells)
    expected_train = (
        len(expected_cells)
        * config.get("train_repetitions", 1)
        * len(config.get("train_loads", [0, 1]))
    )
    expected_test = (
        len(expected_cells)
        * config.get("test_repetitions", 1)
        * len(config.get("test_loads", [0]))
    )
    coverage = {
        "expected_training_runs": expected_train,
        "expected_validation_runs": expected_test,
        "scored_validation_runs": len(scored_ids),
        "valid_validation_runs": len(validation),
        "missing_cells": missing_cells,
    }
    complete = (
        not missing_cells
        and len(training) == expected_train
        and len(scored_ids) == expected_test
    )
    return coverage, complete


def _write_report(run_dir: Path, result: dict) -> None:
    """Write the readable quality report."""
    coverage = result["coverage"]
    lines = [
        "# NanoFaaS exploratory calibration",
        "",
        f"Status: **{result['status']}**. Training: {result['training_runs']} runs; "
        f"validation scored: {coverage['scored_validation_runs']}/"
        f"{coverage['expected_validation_runs']} planned runs.",
        "",
        "Guest CPU affinity does not prove hypervisor-level physical affinity. "
        "All results are conditional on this VM, SDK, input and arrival "
        "process. No production profile is published.",
        "",
        f"Service definition: {result['service_definition']}.",
        "",
        "| Metric | Held-out runs | MAE | RMSE | Bias |",
        "|---|---:|---:|---:|---:|",
    ]
    for metric, error in result["errors"].items():
        lines.append(
            f"| {metric} | {error['n']} | {error.get('mae', math.nan):.5g} | "
            f"{error.get('rmse', math.nan):.5g} | "
            f"{error.get('bias', math.nan):.5g} |"
        )
    lines += [
        "",
        "Errors are in ms except SLO probability (fraction, multiply by 100 for "
        "percentage points). Percentiles are interpolated as separate empirical "
        "response surfaces, not added together. Memory is an empirical affine fit "
        "against observed peak occupancy; allocator retention and sampling can "
        "cause underprediction, so this is not a safe memory reservation.",
        "",
        "CPU demand includes runtime and HTTP overhead after subtraction of "
        "measured idle CPU. Congestion is mean queue delay plus positive service "
        "slowdown against the same configuration's sequential low-load baseline. "
        "Cost weights are policy inputs and are not fitted.",
        "",
        "This pilot does not establish steady-state queueing tails, confidence "
        "intervals, co-tenancy validity, transferability to other hardware, or a "
        "certified maximum sustainable throughput. Raw unsuccessful/censored "
        "requests and invalid runs remain in the evidence. See fit.json for CPU "
        "drift, exclusions, individual residuals and resource coefficients.",
    ]
    lines += [
        "",
        "## Managed lifecycle (cached image)",
        "",
        "| Workload | Cold response ms | Warm response ms | Idle dismissal bounds s |",
        "|---|---:|---:|---|",
    ]
    for row in result["lifecycle"]:
        lo, hi = row["idle_dismissal_bounds_s"]
        upper = f"{hi:.3f}" if hi is not None else "not observed"
        lines.append(
            f"| {row['workload']} | {row['cold_response_ms']:.3f} | "
            f"{row['warm_response_ms']:.3f} | [{lo:.3f}, {upper}] |"
        )
    lines += [
        "",
        "Cold response includes the managed wake-up and handler, not image "
        "download. Idle bounds use each observation's recorded idle_origin; no "
        "benchmark stop is issued. fit.json also contains the trapezoidal memory- "
        "time integral and actual CPU consumed over the observed idle window. CPU "
        "budget-time is the configured quota held during idle, not measured CPU "
        "consumption or a physical core reservation. These lifecycle observations "
        "have no held-out error estimate in this pilot.",
    ]
    (run_dir / "report.md").write_text("\n".join(lines) + "\n")


def analyze(run_dir: Path) -> dict:
    """Write fitted parameters, held-out errors and a readable quality report."""
    rows = [
        json.loads(line)
        for line in (run_dir / "summaries.jsonl").read_text().splitlines()
    ]
    hardware = json.loads((run_dir / "hardware.json").read_text())
    config = json.loads((run_dir / "config.json").read_text())
    gate = stability(
        hardware["before"], hardware.get("after", {}), config["cpu_stability_tolerance"]
    )
    infrastructure = _guest_pressure(run_dir, rows, config)
    training = [r for r in rows if r["split"] == "train" and not r["invalid_reasons"]]
    validation = [r for r in rows if r["split"] == "test" and not r["invalid_reasons"]]
    profiles, scored = _score(training, validation)
    error_table = {
        m: errors(
            [(r["predicted"][m], r["observed"][m]) for r in scored if "predicted" in r]
        )
        for m in _METRICS
    }
    resources = {
        workload: _fit_resources(
            [r for r in training if r["workload"] == workload],
            [r for r in validation if r["workload"] == workload],
        )
        for workload in config["workloads"]
    }
    coverage, complete = _coverage(config, rows, training, validation, scored)
    lifecycle_path = run_dir / "lifecycle.jsonl"
    lifecycle_rows = (
        [json.loads(line) for line in lifecycle_path.read_text().splitlines()]
        if lifecycle_path.exists()
        else []
    )
    lifecycle = lifecycle_summary(lifecycle_rows)
    expected_lifecycle = len(config["workloads"]) * config.get(
        "lifecycle_repetitions", 0
    )
    coverage["expected_lifecycle_observations"] = expected_lifecycle
    coverage["completed_lifecycle_observations"] = sum(
        not row["right_censored"] for row in lifecycle
    )
    complete = (
        complete and coverage["completed_lifecycle_observations"] == expected_lifecycle
    )
    result = {
        "status": ("exploratory-complete" if complete else "exploratory-partial")
        if gate["valid"] and coverage["scored_validation_runs"]
        else "not-qualified",
        "profile_use": "diagnostic_only",
        "service_definition": config.get("service_definition", "handler elapsed time"),
        "coverage": coverage,
        "cpu_stability": gate,
        "infrastructure": infrastructure,
        "training_runs": len(training),
        "validation_runs": len(validation),
        "excluded_runs": [
            {"run": r["run"], "reasons": r["invalid_reasons"]}
            for r in rows
            if r["invalid_reasons"]
        ],
        "profiles": profiles,
        "lifecycle": lifecycle,
        "resources": resources,
        "errors": error_table,
        "validation": scored,
        "physical_core_affinity_guaranteed": False,
    }
    (run_dir / "fit.json").write_text(json.dumps(result, indent=2) + "\n")
    _write_report(run_dir, result)
    return result
