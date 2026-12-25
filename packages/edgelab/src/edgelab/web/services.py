"""Ask the services an experiment runs on this computer, and only those."""

import json
import re
import time
from http.client import HTTPConnection, HTTPException
from typing import Any
from urllib.parse import urlencode

LOOPBACK = re.compile(r"http://127\.0\.0\.1:(\d{1,5})/?")


class UnavailableError(Exception):
    """The service cannot answer; the message says why."""


class Service:
    """One service, with a deadline shared by all the questions put to it."""

    def __init__(self, name: str, url: str | None, *, seconds: float = 2) -> None:
        """Refuse an address that is not on this computer."""
        if url is None:
            raise UnavailableError(f"{name} is not running")
        found = LOOPBACK.fullmatch(url)
        if found is None or int(found.group(1)) > 65535:
            raise UnavailableError(f"{name} is not on this computer's loopback")
        self.name, self.port = name, int(found.group(1))
        self.deadline = time.monotonic() + seconds

    def ask(self, path: str, query: dict[str, Any]) -> list[dict[str, Any]]:
        """Return the result list that Prometheus and Loki answer with."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise UnavailableError(f"{self.name} is too slow")
        # Never a proxy, never a redirect: only this port of the loopback.
        connection = HTTPConnection("127.0.0.1", self.port, timeout=left)
        try:
            connection.request("GET", f"{path}?{urlencode(query)}")
            answer = connection.getresponse()
            body = answer.read()
            if answer.status != 200:
                raise UnavailableError(f"{self.name} answered {answer.status}")
            return json.loads(body)["data"]["result"]
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            raise UnavailableError(f"{self.name}: {error}") from error
        finally:
            connection.close()
