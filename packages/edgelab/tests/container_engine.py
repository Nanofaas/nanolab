"""A Docker stand-in that answers `ps` and `inspect` for one container."""

import json

from sonata_tasks.execution.models import CommandTaskSpec, TaskResult

FUNCTION = "word-stats-rust"
IDENTIFIER = "a" * 64
HOST_CONFIG = {
    "CpuShares": 256,
    "NanoCpus": 750_000_000,
    "MemoryReservation": 64 * 1024 * 1024,
    "Memory": 128 * 1024 * 1024,
}
SPEC = {
    "requests": {"cpu": 0.25, "memoryMiB": 64},
    "limits": {"cpu": 0.75, "memoryMiB": 128},
}


class ContainerEngine:
    def __init__(self, name: str) -> None:
        self.seen: list[CommandTaskSpec] = []
        self.ids = [IDENTIFIER]
        self.object = {
            "Id": IDENTIFIER,
            "Name": "/" + name,
            "Image": "sha256:expected",
            "State": {"Running": True},
            "Config": {
                "Labels": {
                    "io.nanofaas.managed": "true",
                    "io.nanofaas.function": FUNCTION,
                    "io.nanofaas.replica": "1",
                }
            },
            "HostConfig": HOST_CONFIG,
        }

    def binding_key(self, role: str) -> str:
        return role

    def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
        self.seen.append(task)
        if task.argv[:2] == ("docker", "ps"):
            stdout = "\n".join(self.ids)
        elif task.argv[:2] == ("docker", "inspect"):
            if task.argv[-1] not in (IDENTIFIER, self.object["Name"].lstrip("/")):
                return TaskResult(
                    task_id="",
                    status="failed",
                    return_code=1,
                    stderr="error: no such object",
                )
            if "{{.Image}}" in task.argv:
                stdout = self.object["Image"]
            elif "--format={{json .HostConfig}}" in task.argv:
                stdout = json.dumps(self.object["HostConfig"])
            else:
                stdout = json.dumps(self.object)
        else:
            raise AssertionError(task.argv)
        return TaskResult(task_id="", status="passed", return_code=0, stdout=stdout)
