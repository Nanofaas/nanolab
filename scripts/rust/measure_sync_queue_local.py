"""Run the synchronous admission profile through the Rust queue probe."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("binary", type=Path)
binary = parser.parse_args().binary.resolve(strict=True)

from check_async_queue_local import check_queue

settings = (
    "--nanofaas.admission.profile=SYNC_QUEUE",
    "--nanofaas.invocation.async-enabled=true",
    "--sync-queue.admission-enabled=false",
    "--sync-queue.max-queue-wait=10s",
)
with tempfile.TemporaryDirectory(prefix="nanofaas-sync-release-") as root:
    result = check_queue(binary, Path(root), extra_args=settings)
result.update(
    binarySha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
    executableBytes=binary.stat().st_size,
    startupArguments=settings,
    scope="Existing 16-execution queue probe through SYNC_QUEUE with explicit async capability; three RSS checkpoints, not sampled peak, soak or complete edge footprint.",
)
print(json.dumps(result, indent=2))
