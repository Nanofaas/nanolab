"""Small, anonymous samples of two recorded runs, copied for each test."""

import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def oracle_run(tmp_path) -> Path:
    """Finish without errors, with evidence that is not valid."""
    return Path(shutil.copytree(FIXTURES / "oracle", tmp_path / "runs/oracle"))


@pytest.fixture
def failed_run(tmp_path) -> Path:
    """Stop before any machine exists."""
    return Path(shutil.copytree(FIXTURES / "failed", tmp_path / "runs/failed"))
