"""Small, anonymous samples of two recorded runs, copied for each test."""

import json
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qsl, urlsplit

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def oracle_run(tmp_path) -> Path:
    """Finish without errors, with evidence that is not valid."""
    return Path(shutil.copytree(FIXTURES / "oracle", tmp_path / "runs/oracle"))


@pytest.fixture
def failed_run(tmp_path) -> Path:
    """Stop before any machine exists."""
    return Path(shutil.copytree(FIXTURES / "failed", tmp_path / "runs/failed"))


class FakeService:
    """An HTTP server on the loopback that records what it is asked."""

    def __init__(self):
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.answer = lambda _path, _query: {}
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                address = urlsplit(self.path)
                query = dict(parse_qsl(address.query))
                service.requests.append((address.path, query))
                body = json.dumps(service.answer(address.path, query)).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()


@pytest.fixture
def service():
    fake = FakeService()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()
