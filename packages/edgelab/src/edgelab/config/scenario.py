"""The scenario file of the three experiment workflows."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from edgelab.config.settings import OneShotConfig


class OneShotScenario(BaseModel):
    """What an experiment measures; every option it does not read is refused."""

    model_config = ConfigDict(extra="forbid")

    workflow: Literal[
        "one-shot-calibration", "one-shot-qualification", "one-shot-experiment"
    ]
    backend: Literal["container", "containerd", "k8s"] | None = None
    functions: list[str] = Field(min_length=1)
    one_shot: OneShotConfig | None = Field(default=None, alias="oneShot")
    recipe_profile: Path | None = Field(default=None, alias="recipeProfile")
    control_plane_runtime: Literal["jvm", "native"] = Field(
        default="jvm", alias="controlPlaneRuntime"
    )
    # Accepted only empty, as a serialized scenario writes them.
    control_plane_image: str | None = Field(default=None, alias="controlPlaneImage")
    function_images: dict[str, str] = Field(
        default_factory=dict, alias="functionImages"
    )

    @model_validator(mode="after")
    def validate_workflow(self) -> OneShotScenario:
        """Reject a scenario that lacks what its workflow starts from."""
        if self.one_shot is None or self.backend != "container":
            raise ValueError("one-shot requires container backend and oneShot settings")
        if self.control_plane_image is not None or self.function_images:
            raise ValueError(
                "one-shot does not support controlPlaneImage or functionImages "
                "overrides; select images through recipeProfile and the runtime "
                "distribution"
            )
        if set(self.functions) != set(self.one_shot.functions):
            raise ValueError("oneShot functions must match the scenario")
        if self.workflow != "one-shot-calibration" and self.one_shot.profile is None:
            raise ValueError("one-shot qualification/experiment requires a profile")
        if (
            self.workflow == "one-shot-experiment"
            and self.one_shot.qualification is None
        ):
            raise ValueError("one-shot experiment requires timing qualification")
        return self
