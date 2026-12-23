#!/usr/bin/env python3
"""Record local fixture HTTP exchanges without changing NanoLab or NanoFaaS.

Link this file as `curl` in a temporary PATH directory and set
NANOLAB_HTTP_EVIDENCE to a dedicated run directory. Only loopback URLs are traced;
other curl uses are delegated unchanged. Use solely with secret-free fixtures.
The real curl's status and streams are preserved. Trace files include response
headers and bodies even when the caller uses --output or --fail.
"""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit


def main() -> None:
    arguments = sys.argv[1:]
    output = os.environ.get("NANOLAB_HTTP_EVIDENCE")
    urls = [urlsplit(a) for a in arguments if a.startswith(("http://", "https://"))]
    local = urls and all(u.hostname in {"localhost", "127.0.0.1", "::1"} for u in urls)
    if not output or not local:
        os.execv("/usr/bin/curl", ["curl", *arguments])
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex
    trace = directory / f"{name}.trace"
    result = subprocess.run(
        ["/usr/bin/curl", "--trace-ascii", str(trace), *arguments], check=False
    )
    (directory / f"{name}.json").write_text(
        json.dumps(
            {
                "argv": arguments,
                "returncode": result.returncode,
                "trace": trace.name,
            },
            indent=2,
        )
        + "\n"
    )
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
