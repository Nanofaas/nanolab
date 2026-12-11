import pytest

from nanolab.calibration.analysis import affine_fit, interpolate, stability
from nanolab.calibration.config import CalibrationConfig


def test_interpolation_uses_only_training_and_rejects_extrapolation():
    points = [(1.0, 10.0), (3.0, 30.0)]
    assert interpolate(points, 2.0) == 20.0
    assert interpolate(points, 1.0) == 10.0
    with pytest.raises(ValueError, match="outside"):
        interpolate(points, 4.0)


def test_affine_memory_fit_and_unidentified_slope():
    assert affine_fit([(0, 10), (1, 12), (4, 18)]) == pytest.approx((10, 2))
    with pytest.raises(ValueError, match="identif"):
        affine_fit([(1, 12), (1, 13)])


def test_cpu_gate_rejects_drift_and_missing_samples():
    assert stability({0: [1, 1, 1]}, {0: [1.01, 1, 1]}, 0.15)["valid"]
    assert not stability({0: [1, 1, 1]}, {0: [1.4, 1.4, 1.4]}, 0.15)["valid"]
    assert not stability({0: [1]}, {0: [1]}, 0.15)["valid"]


def test_config_rejects_overlapping_cpu_sets_and_nonfinite_values():
    with pytest.raises(ValueError, match="disjoint"):
        CalibrationConfig(
            control_plane_image="example", function_cpus=[0], platform_cpus=[0]
        )
    with pytest.raises(ValueError, match="finite"):
        CalibrationConfig(control_plane_image="example", quotas=[float("nan")])


def test_offline_analysis_scores_held_out_values_without_training_leakage(tmp_path):
    import json

    from nanolab.calibration.analysis import analyze

    metrics = [
        "service_mean_ms",
        "service_p25_ms",
        "service_p50_ms",
        "service_p95_ms",
        "response_mean_ms",
        "response_p95_ms",
        "queue_mean_ms",
        "congestion_ms",
        "slo_violation_fraction",
    ]
    rows = []
    for name, split, rate, value in [
        ("a", "train", 1, 10),
        ("b", "train", 3, 30),
        ("c", "test", 2, 99),
    ]:
        rows.append(
            {
                "run": name,
                "split": split,
                "workload": "cpu",
                "concurrency": 1,
                "quota": 1,
                "offered_rps": rate,
                "invalid_reasons": [],
                "cpu_s_per_request": 0.01,
                "max_active": 1,
                "memory_peak_mib": 12,
                "idle_memory_mib": 10,
                **dict.fromkeys(metrics, value),
            }
        )
    (tmp_path / "summaries.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows)
    )
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "workloads": ["cpu"],
                "cpu_stability_tolerance": 0.15,
                "service_definition": "Rust SDK physical slot occupancy",
            }
        )
    )
    (tmp_path / "hardware.json").write_text(
        json.dumps({"before": {"0": [1, 1, 1]}, "after": {"0": [1, 1, 1]}})
    )
    result = analyze(tmp_path)
    assert result["validation"][0]["predicted"]["service_mean_ms"] == 20
    assert result["errors"]["service_mean_ms"]["mae"] == 79
    assert result["resources"]["cpu"]["memory_base_mib"] == 10
    assert result["resources"]["cpu"]["memory_per_active_mib"] == 2
    assert result["service_definition"] == "Rust SDK physical slot occupancy"
    assert "Rust SDK physical slot occupancy" in (tmp_path / "report.md").read_text()
    assert "macOS" not in (tmp_path / "report.md").read_text()
    # A second configured cell with no evidence must not inherit this cell's success.
    config = json.loads((tmp_path / "config.json").read_text())
    config.update(concurrency=[1, 4], quotas=[1])
    (tmp_path / "config.json").write_text(json.dumps(config))
    partial = analyze(tmp_path)
    assert partial["status"] == "exploratory-partial"
    assert partial["coverage"]["scored_validation_runs"] == 1
    assert partial["coverage"]["missing_cells"]


def test_lifecycle_summary_preserves_censoring_and_integrates_only_observed_window():
    from nanolab.calibration.analysis import lifecycle_summary

    rows = [
        {
            "workload": "cpu",
            "quota": 0.5,
            "cold": {"response_ms": 400},
            "warm": {"response_ms": 20},
            "idle_lower_bound_s": 68,
            "idle_upper_bound_s": 70,
            "right_censored": False,
            "idle_origin": "loadgen acknowledgement received on stack",
            "samples": [
                {
                    "elapsed_s": 1,
                    "memory.current": str(10 * 2**20),
                    "cpu.stat": "usage_usec 1000000",
                },
                {
                    "elapsed_s": 3,
                    "memory.current": str(14 * 2**20),
                    "cpu.stat": "usage_usec 1200000",
                },
            ],
        }
    ]
    result = lifecycle_summary(rows)[0]
    assert result["idle_memory_mib_s_observed"] == 24
    assert result["idle_cpu_s_observed"] == pytest.approx(0.2)
    assert result["cpu_budget_core_s_bounds"] == [34, 35]
    assert result["idle_origin"] == rows[0]["idle_origin"]
    rows[0].update(right_censored=True, idle_upper_bound_s=None)
    result = lifecycle_summary(rows)[0]
    assert result["idle_dismissal_bounds_s"] == [68, None]
    assert result["cpu_budget_core_s_bounds"] == [34, None]


def test_guest_core_utilization_counts_idle_and_iowait_as_nonbusy():
    from nanolab.calibration.analysis import guest_utilization

    before = "cpu2 10 0 10 80 0 0 0 0 0 0\ncpu3 0 0 0 100 0 0 0 0 0 0\n"
    after = "cpu2 20 0 20 150 10 0 0 0 0 0\ncpu3 0 0 0 200 0 0 0 0 0 0\n"
    assert guest_utilization(before, after, [2, 3]) == pytest.approx(0.2)
