"""Run the pinned platform probe directly and via NanoLab on a faulty endpoint."""

import hashlib
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nanolab.app.main import app


class Unavailable(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(503)
        self.end_headers()
        self.wfile.write(b'{"error":"UNAVAILABLE"}')


@pytest.mark.nanofaas
def test_bom_probe_gives_the_same_verdict_directly_and_through_nanolab(tmp_path):
    root = Path(os.environ["NANOFAAS_PLATFORM_ROOT"]).resolve()
    sources = yaml.safe_load((root / "bom.yaml").read_bytes())["sources"]
    script = root / "scripts/core_contract.py"
    digest = hashlib.sha256(script.read_bytes()).hexdigest()
    with HTTPServer(("127.0.0.1", 0), Unavailable) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for role in ("java", "rust"):
                revision = sources[role]["rev"]
                direct = tmp_path / f"{role}-direct.json"
                delegated = tmp_path / f"{role}-delegated.json"
                args = [
                    "--base-url",
                    f"http://127.0.0.1:{server.server_port}",
                    "--target-revision",
                    revision,
                    "--output",
                ]
                process = subprocess.run(
                    [sys.executable, "-I", script, *args, direct],
                    timeout=20,
                    check=False,
                )
                cli = CliRunner().invoke(
                    app,
                    [
                        "conformance",
                        "--platform-root",
                        str(root),
                        *args,
                        str(delegated),
                    ],
                )
                assert cli.exit_code == process.returncode == 1
                assert direct.read_bytes() == delegated.read_bytes()
                report = json.loads(delegated.read_bytes())
                assert report["targetRevision"] == revision
                assert report["suiteSha256"] == digest
                assert report["profile"] == "core"
                assert not report["passed"]
                assert any(
                    case["actual"] == [503, "UNAVAILABLE"] and not case["passed"]
                    for case in report["cases"]
                )
        finally:
            server.shutdown()
            thread.join()
