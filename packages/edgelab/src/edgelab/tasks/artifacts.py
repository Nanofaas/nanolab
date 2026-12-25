"""Atomic immutable publication and canonical evidence encoding."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from importlib.metadata import distribution
from importlib.resources import files
from pathlib import Path
from typing import Any


def canonical_bytes(value: Any) -> bytes:
    """Encode reproducible UTF-8 JSON with finite numbers and sorted object keys."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def content_hash(content: bytes) -> str:
    """Return the unprefixed artifact SHA-256."""
    return hashlib.sha256(content).hexdigest()


def write_immutable_artifact(path: Path, content: bytes) -> str:
    """Publish fully written bytes without overwriting any concurrent publication."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(content)
            staged.flush()
            os.fsync(staged.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != content:
                    raise ValueError(
                        f"immutable artifact already differs: {path}"
                    ) from None
        finally:
            temporary.unlink()
    return content_hash(content)


def append_observation(path: Path, value: Any) -> None:
    """Persist every raw observation before processing or further invocations."""
    with path.open("ab") as evidence:
        evidence.write(canonical_bytes(value) + b"\n")
        evidence.flush()


def _files_hash(package: str) -> str:
    root = Path(str(files(package)))
    entries = {
        str(path.relative_to(root)): content_hash(path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.suffix
        in {".py", ".js", ".json", ".yaml", ".yml", ".example", ".tf", ".hcl"}
    }
    return content_hash(canonical_bytes(entries))


def fingerprint_document() -> dict[str, Any]:
    """Describe the code an experiment runs.

    EdgeLab's files include the pinned workbench commit and supervisor image.
    A package that came from a path or a URL, not from an index, is identified
    by its files too: there a version does not fix them.
    """
    document: dict[str, Any] = {
        "edgelabFiles": _files_hash("edgelab"),
        "development": False,
    }
    for name in ("nanolab", "sonata-engine", "sonata-tasks"):
        installed = distribution(name)
        document[name] = {"version": installed.version}
        if origin := installed.read_text("direct_url.json"):
            document[name]["files"] = _files_hash(name.replace("-", "_"))
            if json.loads(origin).get("dir_info", {}).get("editable"):
                document["development"] = True
    return document


def package_fingerprint() -> str:
    """Bind an experiment to the code it runs, a dirty local checkout included."""
    return content_hash(canonical_bytes(fingerprint_document()))


# Appended where an artifact of another implementation is refused.
OTHER_IMPLEMENTATION = (
    "; artifacts made by another installation (editable instead of wheels, other "
    "versions) or before one-shot moved from NanoLab to EdgeLab can be read and "
    "compared, not used by a new run: make them again with this installation"
)
