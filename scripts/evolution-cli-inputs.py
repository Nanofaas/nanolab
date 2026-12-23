"""Opt-in input evidence helper for the existing Java recorder's launch lifetime."""

import hashlib
import json
import re
from pathlib import Path


def verify_fixture(payload: bytes) -> None:
    """Reject non-fixture data before retaining bytes; no credential fields allowed."""
    if payload == b"concurrency: 3\nmaxRetries: 1\ntimeoutMs: 9000\n":
        return

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate fixture key")
            result[key] = value
        return result

    value = json.loads(payload, object_pairs_hook=unique)
    if value in ({"rateMaxPerSecond": 999999}, {"rateMaxPerSecond": -1}):
        return
    if value == {"concurrency": 3, "timeoutMs": 9000, "maxRetries": 1}:
        return
    if isinstance(value, dict):
        image = value.get("image", "")
        expected = {
            "name": "word-stats-java",
            "image": image,
            "executionMode": "DEPLOYMENT",
            "timeoutMs": 5000,
            "concurrency": 2,
            "queueSize": value.get("queueSize"),
            "maxRetries": 3,
        }
        if (
            value == expected
            and value.get("queueSize") in (20, 21)
            and isinstance(image, str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", image)
        ):
            return
    raise ValueError(
        "Refusing raw retention: input is not an approved secret-free fixture"
    )


def capture_inputs(argv: list[str], directory: Path, name: str) -> Path:
    """Preserve every reviewed --file input before the existing recorder launches."""
    inputs = []
    for index, arg in enumerate(argv):
        if arg == "--file":
            value, position = argv[index + 1], index + 1
        elif arg.startswith("--file="):
            value, position = arg.split("=", 1)[1], index
        else:
            continue
        path = Path(value)
        before = path.stat()
        payload = path.read_bytes()
        after = path.stat()
        if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, len(payload)):
            raise ValueError("File input changed while capturing before launch")
        verify_fixture(payload)
        digest = hashlib.sha256(payload).hexdigest()
        stored = digest + ".input"
        target = directory / stored
        if target.exists() and target.read_bytes() != payload:
            raise ValueError("Input content-address collision")
        target.write_bytes(payload)
        inputs.append(
            {
                "argv_index": position,
                "path": value,
                "stored": stored,
                "sha256": digest,
                "bytes": len(payload),
            }
        )
    receipt = {
        "schema_version": 1,
        "argv": argv,
        "inputs": inputs,
        "capture_phase": "before subprocess.run",
        "cwd": str(Path.cwd()),
        "fixture_review": (
            "Exact numeric config/patch or word-stats deployment "
            "manifest; no env/credentials accepted"
        ),
    }
    target = directory / f"{name}.inputs.json"
    target.write_text(json.dumps(receipt, indent=2) + "\n")
    return target
