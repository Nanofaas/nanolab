"""Empirical statistics shared by calibration, comparison and one-shot."""

from __future__ import annotations


def quantile(values: list[float], probability: float) -> float:
    """Compute the linearly interpolated empirical quantile (Hyndman-Fan type 7)."""
    if not values or not 0 <= probability <= 1:
        raise ValueError("quantile needs samples and a probability")
    ordered = sorted(values)
    index = (len(ordered) - 1) * probability
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)
