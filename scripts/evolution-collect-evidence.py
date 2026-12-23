#!/usr/bin/env python3
"""Collect only allowlisted pilot artifacts, preserving their original bytes.

Never traverse staged sources, credentials or kubeconfigs. Logical manifest
paths name decompressed bytes; metadata from the HTTP recorder stays plain JSON.
"""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

FILES = {
    "run-metadata.json",
    "workflow.jsonl",
    "sonata.jsonl",
    "summary.json",
    "k6-summary.json",
    "report.html",
    "prometheus-snapshot.json",
    "build-metadata.json",
    "resource-series.json",
    "concurrency-series.json",
    "k8s-queue-burst.json",
    "loaded-images.json",
    "measurement-verdict.json",
    "terminal.json",
    "helper-image-metadata.json",
}
RECIPE_FILES = (
    "recipe/recipe.yaml",
    "recipe/recipe-inputs.json",
    "recipe/distribution/distribution.json",
)


def collect(workspace: Path, target: Path) -> dict[str, str]:
    """Copy a single run's public receipts without copying its source workspace."""
    if target.exists():
        raise ValueError(f"Refusing to overwrite evidence: {target}")
    runs = [
        run
        for run in (workspace / "runs").iterdir()
        if run.is_dir() and run.name.startswith(("recipe-", "heap-analysis-"))
    ]
    if len(runs) != 1:
        raise ValueError("Expected exactly one pilot run")
    target.mkdir(parents=True)
    manifest = {}

    def save(source: Path, relative: str, *, compress: bool = True) -> None:
        if source.is_symlink():
            raise ValueError(f"Refusing artifact symlink: {source}")
        raw = source.read_bytes()
        destination = target / (relative + (".gz" if compress else ""))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(gzip.compress(raw, mtime=0) if compress else raw)
        manifest[relative] = hashlib.sha256(raw).hexdigest()

    run = runs[0]
    for source in sorted(run.iterdir()):
        if source.is_file() and (
            source.name in FILES
            or source.name.startswith(("image-", "compose-ps-", "k8s-image-"))
        ):
            save(source, source.name)
    for relative in RECIPE_FILES:
        source = run / relative
        if source.is_file():
            save(source, source.name)
    snapshot = run / "metrics/prometheus-snapshot.json"
    if snapshot.is_file():
        save(snapshot, "metrics/prometheus-snapshot.json")
    for source in sorted((workspace / "http").glob("*")):
        if source.is_file() and source.suffix in {".json", ".trace"}:
            save(source, f"http/{source.name}", compress=source.suffix == ".trace")
    (target / "sha256.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    print(json.dumps(collect(args.workspace, args.target), indent=2))
