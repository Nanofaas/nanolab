"""Reproduce the benchmark shapes from the Java campaign fixtures."""

import pytest
from pydantic import ValidationError

from nanolab.config.scenario import ScenarioConfig
from nanolab.plans.loadtest import _default_stages


def scenario(**fields):
    return ScenarioConfig.model_validate(
        {
            "workflow": "loadtest",
            "backend": "container",
            "functions": ["word-stats-java"],
            **fields,
        }
    )


@pytest.mark.parametrize(
    ("profile", "options", "expected"),
    [
        ("quick", {}, "5s:3,15s:8,15s:12,5s:0"),
        ("standard", {}, "10s:5,30s:10,30s:20,30s:20,10s:0"),
        ("stress", {}, "20s:10,60s:20,60s:35,60s:35,20s:0"),
        ("quick", {"loadVus": 24}, "5s:6,15s:16,15s:24,5s:0"),
        ("standard", {"loadVus": 30}, "10s:8,30s:15,30s:30,30s:30,10s:0"),
        ("custom", {"loadSeconds": 120}, "12s:5,36s:10,48s:20,18s:20,6s:0"),
        (
            "custom",
            {"loadSeconds": 120, "loadVus": 40},
            "12s:10,36s:20,48s:40,18s:40,6s:0",
        ),
        ("custom", {"loadSeconds": 30, "loadVus": 1}, "5s:1,10s:1,12s:1,5s:1,5s:0"),
    ],
)
def test_benchmark_shapes(profile, options, expected):
    config = scenario(loadProfile=profile, **options)
    assert ",".join(f"{d}:{v}" for d, v in _default_stages(config)) == expected


@pytest.mark.parametrize(
    "options",
    [
        {"loadProfile": "custom"},
        {"loadProfile": "custom", "loadSeconds": 29},
        {"loadProfile": "quick", "loadSeconds": 120},
        {"loadProfile": "quick", "loadVus": 0},
        {"loadProfile": "stress", "autoscaling": True},
        {"loadProfile": "stress", "concurrencyControl": True},
        {"loadProfile": "standard", "functions": ["a", "b"]},
        {"loadProfile": "standard", "workflow": "validate"},
        {"loadProfile": "quick", "loadScale": 2},
        {"loadSeconds": 120},
    ],
)
def test_benchmark_shapes_reject_conflicting_protocols(options):
    with pytest.raises(ValidationError):
        scenario(**options)
