"""Shared test doubles.

The client takes its HTTP layer and its sleep function as constructor
arguments, so the whole library can be exercised with a scripted transport and
a sleep that records instead of waiting. Nothing here opens a socket.
"""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from servicenow_scraper.client import TableClient
from servicenow_scraper.credentials import Credentials
from servicenow_scraper.transport import Response

TEST_HOST = "dev00001.service-now.com"
TEST_USER = "api.reader"
TEST_PASSWORD = "correct-horse-battery-staple"

TEST_ENV = {
    "SN_INSTANCE": "dev00001",
    "SN_USER": TEST_USER,
    "SN_PASS": TEST_PASSWORD,
}


def credentials(password: str = TEST_PASSWORD) -> Credentials:
    return Credentials(host=TEST_HOST, user=TEST_USER, password=password)


def json_response(
    payload: Any, *, status: int = 200, headers: Mapping[str, str] | None = None
) -> Response:
    """A Response carrying ``payload`` as a JSON body."""
    return Response(
        status=status,
        headers=dict(headers or {"content-type": "application/json"}),
        body=json.dumps(payload).encode("utf-8"),
    )


def page(records: Sequence[Mapping[str, Any]], **kwargs: Any) -> Response:
    """A Response shaped like the Table API's ``{"result": [...]}`` envelope."""
    return json_response({"result": list(records)}, **kwargs)


def make_records(count: int, *, start: int = 0) -> list[dict[str, str]]:
    """``count`` minimal incident-like records with predictable numbers."""
    return [
        {"number": f"INC{start + index:07d}", "sys_id": f"{start + index:032x}"}
        for index in range(count)
    ]


@dataclass
class Call:
    """One request the client made."""

    url: str

    headers: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 0.0

    @property
    def params(self) -> dict[str, str]:
        """Query parameters of the request URL, flattened to single values."""
        query = urllib.parse.urlsplit(self.url).query
        return dict(urllib.parse.parse_qsl(query, keep_blank_values=True))

    @property
    def path(self) -> str:
        return urllib.parse.urlsplit(self.url).path


class FakeTransport:
    """Replays a script of responses and records every call.

    A scripted item that is an ``Exception`` is raised instead of returned,
    which is how network-level failures are simulated. Running past the end of
    the script fails the test loudly rather than silently returning nothing.
    """

    def __init__(self, *script: Response | Exception) -> None:
        self.script: list[Response | Exception] = list(script)
        self.calls: list[Call] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> Response:
        self.calls.append(Call(url=url, headers=dict(headers), timeout=timeout))
        if not self.script:
            raise AssertionError(
                f"unexpected request #{len(self.calls)} to {url!r}: "
                "the transport script is exhausted"
            )
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    @property
    def urls(self) -> list[str]:
        return [call.url for call in self.calls]

    @property
    def call_count(self) -> int:
        return len(self.calls)


class RecordingSleep:
    """Stands in for :func:`time.sleep`, capturing the delays requested."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def make_client(
    transport: FakeTransport,
    *,
    sleep: RecordingSleep | None = None,
    password: str = TEST_PASSWORD,
    **kwargs: Any,
) -> TableClient:
    """A TableClient wired to the fake transport, with sane test defaults."""
    kwargs.setdefault("max_retries", 2)
    return TableClient(
        credentials(password),
        transport=transport,
        sleep=sleep or RecordingSleep(),
        **kwargs,
    )
