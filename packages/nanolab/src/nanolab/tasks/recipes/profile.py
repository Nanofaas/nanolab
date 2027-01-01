"""Read recipe YAML without allowing duplicate pins."""

from pathlib import Path
from typing import Any

import yaml

from nanolab.tasks.recipes.workflow import require_object


class _ProfileLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate release recipe YAML key")
        return super().construct_mapping(node, deep=deep)


def read_profile(path: Path) -> dict[str, Any]:
    """Parse a profile with unique keys and a mapping at its root."""
    data = yaml.load(path.read_bytes(), Loader=_ProfileLoader)  # nosec B506
    return require_object(data, path.name)
