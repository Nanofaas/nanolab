"""Peer-restricted loadgen service; its target is fixed at startup, never by a job."""

import asyncio
import hmac
import json
import math
import re
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

from nanolab.calibration.measurement import arrivals, invoke


def configure_keepalive(connection: socket.socket) -> None:
    """Keep long silent control RPCs below Azure's four-minute flow timeout."""
    idle_option = getattr(socket, "TCP_KEEPIDLE", None)
    if idle_option is None:
        idle_option = socket.TCP_KEEPALIVE
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    connection.setsockopt(socket.IPPROTO_TCP, idle_option, 60)
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 20)
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)


def validate_job(job: dict) -> None:
    """Bound request volume and filesystem names at the peer boundary."""
    if not re.fullmatch(r"[a-z0-9-]{1,80}", job["id"]):
        raise ValueError("invalid job identifier")
    if job["mode"] not in ("single", "arrivals") or not isinstance(
        job["payload"], dict
    ):
        raise ValueError("invalid job mode or payload")
    if job["mode"] == "arrivals":
        rate, duration = job["rate"], job["duration"]
        if not all(
            type(x) in (int, float) and math.isfinite(x) for x in (rate, duration)
        ):
            raise ValueError("nonfinite load")
        if not 0 < rate <= 500 or not 0 < duration <= 3600 or rate * duration > 50000:
            raise ValueError("job exceeds load budget")


async def execute(job: dict, api: str, destination: Path) -> dict:
    """Run one immutable job on the dedicated generator clock."""
    validate_job(job)
    path = destination / (job["id"] + ".jsonl")
    if path.exists():
        raise ValueError("refusing to repeat or overwrite a loadgen job")
    async with httpx.AsyncClient(
        timeout=60,
        trust_env=False,
        limits=httpx.Limits(max_connections=512, max_keepalive_connections=512),
    ) as client:
        url = api + "/v1/functions/calibration:invoke"
        if job["mode"] == "single":
            rows = [await invoke(client, url, job["payload"], time.monotonic())]
            path.write_text(json.dumps(rows[0]) + "\n")
        else:
            rows = await arrivals(
                client,
                url,
                job["payload"],
                job["rate"],
                job["duration"],
                job["seed"],
                path,
            )
    return {
        "rows": rows,
        "guest_stat": Path("/proc/stat").read_text(),
        "wall_minus_monotonic": time.time() - time.monotonic(),
    }


def serve(api: str, token: str, destination: Path) -> None:
    """Serve authenticated jobs through the peer-only Azure ingress rule."""
    destination.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            configure_keepalive(self.connection)

        def do_POST(self):
            if not hmac.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + token
            ):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("invalid body size")
                result = asyncio.run(
                    execute(json.loads(self.rfile.read(length)), api, destination)
                )
                body = json.dumps(result, allow_nan=False).encode()
                self.send_response(200)
            except (ValueError, KeyError, OSError, httpx.HTTPError) as error:
                body = json.dumps({"error": str(error)}).encode()
                self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    HTTPServer(("0.0.0.0", 8090), Handler).serve_forever()  # nosec B104: bounded peer NSG


if __name__ == "__main__":
    serve(sys.argv[1], Path(sys.argv[2]).read_text().strip(), Path(sys.argv[3]))
