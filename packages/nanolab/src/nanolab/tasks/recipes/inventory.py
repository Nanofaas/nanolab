"""Capture and verify the source inventory used by module-cost builds."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# Collect archive and VM entries without following links.
_INVENTORY_SCRIPT = r"""
import hashlib, json, os, re, stat, sys
from pathlib import Path
root = Path(sys.argv[1])
entries = {}
for directory, dirs, files in os.walk(root, followlinks=False):
    for name in sorted(dirs + files):
        path = Path(directory) / name
        info = path.lstat()
        entry = {"mode": stat.S_IMODE(info.st_mode)}
        if stat.S_ISLNK(info.st_mode):
            entry.update(type="symlink", target=os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            entry.update(type="directory")
        elif stat.S_ISREG(info.st_mode):
            h = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024*1024), b""):
                    h.update(chunk)
            entry.update(type="file", sha256=h.hexdigest())
        else:
            raise ValueError("Unsupported source entry: " + str(path))
        entries[str(path.relative_to(root))] = entry
caches = [".gradle"]
projects = {"."}
for name in ("settings.gradle", "settings.gradle.kts"):
    settings = root / name
    if settings.is_file() and not settings.is_symlink():
        text = settings.read_text()
        includes = re.findall(r"\binclude\s*(?:\(([^)]*)\)|([^\n;]+))", text)
        for parenthesized, plain in includes:
            for project in re.findall(r"['\"]([^'\"]+)['\"]", parenthesized or plain):
                projects.add(project.strip(":").replace(":", "/"))
        mapping = (
            r"project\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"
            r"\.projectDir\s*=\s*file\(\s*['\"]([^'\"]+)['\"]\s*\)"
        )
        for project, directory in re.findall(mapping, text):
            projects.discard(project.strip(":").replace(":", "/"))
            projects.add(directory)
        # Nanofaas/nanofaas-control-plane-java#258 moved the settings plugin
        # from the source tree to the published io.github.nanofaas.build.
        plugins = (
            "it.unimib.datai.nanofaas.control-plane-modules",
            "io.github.nanofaas.build",
        )
        if any(plugin in text for plugin in plugins):
            for path in entries:
                parts = Path(path).parts
                if parts[:2] != ("platform", "modules"):
                    continue
                provider = len(parts) == 5 and parts[2] == "deployment-provider"
                if (len(parts) == 4 or provider) and parts[-1] == "module.properties":
                    module = Path(path).parent
                    projects.add(str(module))
                    if str(module / "api/build.gradle") in entries:
                        projects.add(str(module / "api"))
        expression = r"includeBuild\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"
        for path in re.findall(expression, text):
            included = Path(path)
            if included.is_absolute() or ".." in included.parts:
                raise ValueError("Unsafe included Gradle build")
            names = ("settings.gradle", "settings.gradle.kts")
            if any((root / included / f).is_file() for f in names):
                caches.append(str(included / ".gradle"))
                projects.add(str(included))
for project in projects:
    if Path(project).is_absolute() or ".." in Path(project).parts:
        raise ValueError("Unsafe Gradle project path")
payload = {
    "schema": 1, "entries": entries, "gradleCaches": sorted(set(caches)),
    "gradleProjects": sorted(projects),
}
Path(sys.argv[2]).write_text(
    json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
"""


def capture_source_inventory(source_tree: Path, destination: Path) -> Path:
    """Freeze every archive entry, including tracked files inside build directories."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".partial")
    try:
        subprocess.run(
            (sys.executable, "-c", _INVENTORY_SCRIPT, str(source_tree), str(partial)),
            check=True,
            timeout=600,
        )
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


def verify_source_inventory(
    inventory: dict, current_inventory: dict, source: Path
) -> None:
    """Compare source receipts, allowing only source-derived Gradle outputs."""
    expected = inventory["entries"]
    current = current_inventory["entries"]
    writable = set(inventory["gradleCaches"])
    writable.update(
        str(Path(project) / "build") for project in inventory["gradleProjects"]
    )
    for name, entry in expected.items():
        if current.get(name) != entry:
            raise ValueError(f"Build source inventory changed: {name}")
    for name, entry in current.items():
        if entry["type"] == "symlink":
            target = Path(entry["target"])
            # Even generated links must stay within their permitted output subtree.
            resolved = (source / name).parent / target
            normalized = Path(os.path.normpath(resolved))
            if target.is_absolute() or not normalized.is_relative_to(source):
                raise ValueError(f"Build source symlink escapes: {name}")
            if name not in expected and not any(
                normalized.is_relative_to(source / root)
                for root in writable
                if name == root or name.startswith(root + "/")
            ):
                raise ValueError(f"Build source output symlink escapes: {name}")
        if name not in expected and not any(
            name == root or name.startswith(root + "/") for root in writable
        ):
            raise ValueError(f"Unexpected build source entry: {name}")
