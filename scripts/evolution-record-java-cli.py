#!/usr/bin/env python3
"""Record secret-free Java CLI fixture output without changing its artifact.

Install as bin/java in a temporary JAVA_HOME, with NANOLAB_REAL_JAVA set to the
original Java executable and NANOLAB_CLI_EVIDENCE to an owned evidence directory.
The server and non-CLI commands exec the original Java directly, preserving PID
and signal ownership. CLI exit status and output bytes are preserved.
"""

import hashlib
import json
import os
import runpy
import subprocess
import sys
import uuid
from pathlib import Path

if __name__ == "__main__":
    java = os.environ["NANOLAB_REAL_JAVA"]
    arguments = sys.argv[1:]
    output = os.environ.get("NANOLAB_CLI_EVIDENCE")
    if not output or not any("/cli/lib/" in arg for arg in arguments):
        os.execv(java, [java, *arguments])
    directory = Path(output)
    input_evidence = {}
    if os.environ.get("NANOLAB_CLI_CAPTURE_INPUTS") == "1":
        directory.mkdir(parents=True, exist_ok=True)
        name = uuid.uuid4().hex
        helper = Path(__file__).resolve().with_name("evolution-cli-inputs.py")
        receipt = runpy.run_path(str(helper))["capture_inputs"](
            arguments, directory, name
        )
        input_evidence = {
            "input_receipt": receipt.name,
            "input_receipt_sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(),
        }
    result = subprocess.run([java, *arguments], capture_output=True, check=False)
    directory.mkdir(parents=True, exist_ok=True)
    if not input_evidence:
        name = uuid.uuid4().hex
    (directory / f"{name}.stdout.log").write_bytes(result.stdout)
    (directory / f"{name}.stderr.log").write_bytes(result.stderr)
    (directory / f"{name}.json").write_text(
        json.dumps(
            {"argv": arguments, "returncode": result.returncode, **input_evidence},
            indent=2,
        )
        + "\n"
    )
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    sys.exit(result.returncode)
