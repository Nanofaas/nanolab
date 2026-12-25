"""The load generator's payload comes from the repository-owned corpora."""

from __future__ import annotations

from pathlib import Path

import pytest

from nanolab.application.loadtest_policy import payload_corpus_path
from nanolab.config import ScenarioConfig
from nanolab.functions.catalog import catalog_root


def _config(**overrides) -> ScenarioConfig:
    base = {
        "workflow": "loadtest",
        "backend": "container",
        "concurrencyControl": True,
        "functions": ["word-stats-java"],
    }
    base.update(overrides)
    return ScenarioConfig(**base)


def test_no_profile_means_the_generator_keeps_its_built_in_text(tmp_path: Path) -> None:
    assert payload_corpus_path(_config(), tmp_path, "word-stats-java") is None


@pytest.mark.nanofaas
def test_a_profile_resolves_to_the_family_corpus(tmp_path: Path) -> None:
    corpus = catalog_root() / "functions/word-stats/payloads/performance-medium.json"

    resolved = payload_corpus_path(
        _config(payloadProfile="medium"), tmp_path, "word-stats-java"
    )

    assert resolved == corpus


@pytest.mark.nanofaas
def test_the_family_is_shared_across_runtimes(tmp_path: Path) -> None:
    """word-stats-java and word-stats-java-lite are one family, and one corpus.

    That is the point of the corpora: the same bytes replayed against different
    runtimes, so a difference between them is the runtime and not the input.
    """
    corpus = catalog_root() / "functions/word-stats/payloads/performance-large.json"

    for function in ("word-stats-java", "word-stats-java-lite"):
        assert (
            payload_corpus_path(
                _config(functions=[function], payloadProfile="large"),
                tmp_path,
                function,
            )
            == corpus
        )


@pytest.mark.nanofaas
def test_a_missing_corpus_fails_loudly(tmp_path: Path, monkeypatch) -> None:
    """Silently falling back would leave the run measuring an idle function.

    That is exactly the failure this knob exists to prevent, so it must not be
    the failure mode of the knob itself.
    """
    monkeypatch.setattr(
        "nanolab.application.loadtest_policy.family_input",
        lambda root, family, name: tmp_path / name,
    )
    with pytest.raises(FileNotFoundError, match=r"performance-medium\.json"):
        payload_corpus_path(
            _config(payloadProfile="medium"), tmp_path, "word-stats-java"
        )
