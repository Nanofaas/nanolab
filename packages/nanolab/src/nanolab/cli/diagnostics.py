"""Shared host prerequisite diagnostics."""

from nanolab.runner import missing_executables as _missing_executables

REQUIRED_EXECUTABLES = ("docker", "ssh")


def missing_executables(required: tuple[str, ...] = REQUIRED_EXECUTABLES) -> list[str]:
    """Return the names in `required` that are not on the host's PATH."""
    return _missing_executables(required)
