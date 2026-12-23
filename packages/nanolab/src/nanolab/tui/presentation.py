"""Workflow text formatting, independent of execution and journal identity."""

import re

_LEGACY_TITLES = {
    "Control-plane contract": "Verify control-plane contract",
    "Control-plane info": "Read control-plane information",
    "Independent one-shot service calibration": "Calibrate one-shot services",
    "Owned contract capture network": "Create owned contract capture network",
    "Preflight selected host Minikube": "Check selected host Minikube",
    "Runtime config snapshot": "Read runtime configuration",
}

# Resource release titles can embed an acquisition task's sentence-case title.
# Lowercase that ordinary action word only; preserve names, acronyms and IDs.
_RESOURCE_ACTIONS = frozenset(
    [
        "Archive",
        "Assemble",
        "Bootstrap",
        "Build",
        "Check",
        "Clear",
        "Fetch",
        "Forward",
        "Install",
        "Load",
        "Own",
        "Owned",
        "Pin",
        "Preflight",
        "Prepare",
        "Publish",
        "Stage",
        "Verify",
    ]
)


def step_title(title: str) -> str:
    """Hide ordinal prefixes in every TUI view, retaining names and acronyms."""
    text = re.sub(r"^\s*\d+[.)]\s*", "", title).strip().removesuffix(".")
    text = _LEGACY_TITLES.get(text, text)
    if text.startswith("Replicas of "):
        text = "Read replicas of " + text.removeprefix("Replicas of ")
    if text.startswith("prerequisite "):
        text = "Prepare prerequisites for " + text.removeprefix("prerequisite ")
    if text.startswith("toolchain "):
        text = "Inspect toolchain for " + text.removeprefix("toolchain ")
    if text.startswith("Release "):
        action, _, rest = text.removeprefix("Release ").partition(" ")
        if action in _RESOURCE_ACTIONS:
            text = f"Release {action.lower()} {rest}".rstrip()
    return text[:1].upper() + text[1:]
