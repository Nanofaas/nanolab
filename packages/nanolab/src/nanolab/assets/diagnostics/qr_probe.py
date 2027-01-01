"""QR payload, HTTP and response checks shared by the standalone VM probes."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import struct
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# Keep the original file name so the frozen experiment recipes remain valid.
QR_PAYLOAD_FILE = "experiment-01-qr-1024.json"
QR_PAYLOAD_SHA256 = "75939ab38335f301b61cc12d7aada34d95fee21cbc44757a42383366a7104aa7"
MEASURED_PNG_SHA256 = "aa04cabc94ed3cecf89cabd027588b5c6ca19b1d3bdd2efa6d74c3af9b3086c1"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def invocation_body(payload: bytes) -> bytes:
    """Wrap the protocol payload as a compact invocation request."""
    return json.dumps({"input": json.loads(payload)}, separators=(",", ":")).encode()


def read_qr_payload(path: Path, expected_sha256: str) -> bytes:
    """Check the exact bytes before interpreting the QR request."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("QR payload differs from its declared sha256")
    body = json.loads(raw)
    if (
        not isinstance(body, dict)
        or set(body) != {"text", "size"}
        or not isinstance(body["text"], str)
        or not body["text"]
        or len(body["text"].encode()) > 1024
        or type(body["size"]) is not int
        or not 128 <= body["size"] <= 1024
    ):
        raise ValueError("QR payload is not a qr-code text/size request")
    return raw


def call(
    url: str,
    *,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int | None, bytes, dict[str, str], str | None]:
    """Return status, body, headers and error; an HTTP error status is an answer."""
    request = urllib.request.Request(
        url, data=body, method=method, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.status, answer.read(), dict(answer.headers), None
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers or {}), None
    except (OSError, ValueError) as error:
        return None, b"", {}, f"{type(error).__name__}: {error}"


def media_type(headers: object) -> str | None:
    """Return the media type of a Content-Type header, if there is one."""
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if str(key).lower() == "content-type":
            return str(value).split(";")[0].strip().lower()
    return None


def png_of(
    invoke: dict[str, Any], status: int | None, body: bytes, headers: dict[str, str]
) -> bytes | None:
    """Return the PNG a correct answer carries, or None: the generator's rule."""
    if status != 200:
        return None
    try:
        if invoke["extractor"] == "raw-png":
            if media_type(headers) != "image/png":
                return None
            png = body
        else:
            value = json.loads(body)
            if invoke["extractor"] == "nanofaas-envelope":
                if (
                    not isinstance(value, dict)
                    or value.get("status") != "success"
                    or value.get("statusCode") != 200
                    or value.get("encoding") != "base64"
                    or media_type(value.get("headers")) != "image/png"
                ):
                    return None
                text = value.get("output")
            elif invoke.get("field") is None:
                text = value
            elif invoke["extractor"] == "json-string-base64":
                inner = value.get(invoke["field"]) if isinstance(value, dict) else None
                text = json.loads(inner) if isinstance(inner, str) else None
            else:
                if not isinstance(value, dict) or value.get("error") is not None:
                    return None
                text = value.get(invoke["field"])
            if not isinstance(text, str):
                return None
            png = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(png) < 24 or not png.startswith(PNG_SIGNATURE):
        return None
    width, height = struct.unpack(">II", png[16:24])
    if width != height or width < int(invoke["size"]):
        return None
    expected = invoke.get("pngSha256")
    if expected and hashlib.sha256(png).hexdigest() != expected:
        return None
    return png


def invoke_qr(api: str, body: bytes, check: dict) -> bytes:
    status, data, reply, error = call(
        api + "/qr-code:invoke",
        method="POST",
        body=body,
        headers={"Content-Type": "application/json"},
        timeout=35,
    )
    png = png_of(check, status, data, reply)
    if (
        png is None
        or png[12:16] != b"IHDR"
        or b"IDAT" not in png
        or not png.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
    ):
        raise RuntimeError(f"Invalid QR response: {error or status}")
    return png
