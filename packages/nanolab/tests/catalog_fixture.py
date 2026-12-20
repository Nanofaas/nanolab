"""Create a minimal, indexed function project for isolated planner tests."""

import json
from pathlib import Path


def make_function(
    root: Path,
    family: str,
    sdk: str,
    *,
    name: str | None = None,
    image: str | None = None,
) -> Path:
    index = root / "catalog.yaml"
    data = (
        json.loads(index.read_text())
        if index.exists()
        else {"schemaVersion": 1, "entries": {}}
    )
    data["entries"][family] = {"path": f"functions/{family}"}
    project = root / "functions" / family / sdk
    project.mkdir(parents=True, exist_ok=True)
    index.write_text(json.dumps(data))
    (project.parent / "function.yaml").write_text(json.dumps({"name": family}))
    (project / "Dockerfile").touch()
    (project / "deploy.yaml").write_text(
        json.dumps(
            {
                "name": name or f"{family}-{sdk}",
                "catalog": {
                    "family": family,
                    "defaultImage": image,
                    "defaultPayload": f"{family}-sample.json",
                    "runtime": "exec" if sdk == "bash" else sdk,
                },
                "x-cli": {"build": {"context": ".", "dockerfile": "Dockerfile"}},
            }
        )
    )
    return project
