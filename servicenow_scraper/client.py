"""A client for the ServiceNow Table API.

Standard library only. The HTTP layer is injected (see
:mod:`servicenow_scraper.transport`), so pagination, retry and error mapping
are all exercised in tests without a network.
"""

from __future__ import annotations

import base64
import re
import time
import urllib.parse
from typing import Any, Callable, Iterator, Mapping, Sequence

from .credentials import Credentials
from .errors import (
    ApiError,
    AuthenticationError,
    ConfigError,
    NotFoundError,
    PermissionError_,
    RateLimitError,
    ResponseError,
    ServiceNowError,
    TransportError,
)
from .redact import redact, snippet
from .retry import (
    DEFAULT_BACKOFF_BASE,
    DEFAULT_BACKOFF_CAP,
    DEFAULT_MAX_RETRY_AFTER,
    compute_backoff,
    is_retryable,
    parse_retry_after,
)
from .transport import USER_AGENT, Response, urllib_transport

DEFAULT_TIMEOUT = 30.0
DEFAULT_PAGE_SIZE = 500
DEFAULT_MAX_RETRIES = 4

#: Accepted values for ``sysparm_display_value``.
DISPLAY_VALUE_CHOICES = ("false", "true", "all")

API_PATH = "/api/now/table"

_TABLE_RE = re.compile(r"^[A-Za-z0-9_]+$")

Transport = Callable[[str, Mapping[str, str], float], Response]
Logger = Callable[[str], None]


def validate_table(table: str) -> str:
    """Validate a table name and return it unchanged.

    Table names are restricted to the characters ServiceNow actually uses, so
    a value like ``"incident/../../admin"`` cannot escape the API path.

    Raises:
        ConfigError: if the name is empty or contains anything else.
    """
    name = (table or "").strip()
    if not name:
        raise ConfigError("table name is required")
    if not _TABLE_RE.match(name):
        raise ConfigError(
            f"invalid table name {table!r}: expected letters, digits and "
            "underscores only (for example 'incident' or 'sys_user')"
        )
    return name


def build_query(
    *,
    limit: int,
    offset: int = 0,
    query: str | None = None,
    fields: Sequence[str] | None = None,
    display_value: str = "false",
    exclude_reference_link: bool = False,
) -> str:
    """Build the ``sysparm_*`` query string for one page request.

    Parameter order is fixed so that generated URLs are stable and can be
    asserted directly in tests.

    Raises:
        ConfigError: for a non-positive ``limit``, a negative ``offset`` or an
            unrecognised ``display_value``.
    """
    if limit < 1:
        raise ConfigError("limit must be at least 1")
    if offset < 0:
        raise ConfigError("offset must not be negative")
    if display_value not in DISPLAY_VALUE_CHOICES:
        raise ConfigError(
            f"invalid display_value {display_value!r}: expected one of "
            + ", ".join(DISPLAY_VALUE_CHOICES)
        )

    params: list[tuple[str, str]] = []
    if query:
        params.append(("sysparm_query", query))
    if fields:
        selected = [f.strip() for f in fields if f and f.strip()]
        if selected:
            params.append(("sysparm_fields", ",".join(selected)))
    params.append(("sysparm_display_value", display_value))
    if exclude_reference_link:
        params.append(("sysparm_exclude_reference_link", "true"))
    params.append(("sysparm_limit", str(limit)))
    params.append(("sysparm_offset", str(offset)))
    return urllib.parse.urlencode(params)


def build_url(host: str, table: str, query_string: str = "") -> str:
    """Assemble the absolute Table API URL for ``table`` on ``host``."""
    url = f"https://{host}{API_PATH}/{validate_table(table)}"
    return f"{url}?{query_string}" if query_string else url


def _parse_records(response: Response) -> list[dict[str, Any]]:
    """Unwrap the ``{"result": [...]}`` envelope, checking its shape.

    Kept free of credentials on purpose: the messages raised here quote the
    response body, and :meth:`TableClient._extract_records` is what scrubs
    them. Raises :class:`ResponseError` for any shape that is not records.
    """
    payload = response.json()
    if not isinstance(payload, dict) or "result" not in payload:
        raise ResponseError(
            "unexpected response: no 'result' key in the JSON body. "
            f"Body began: {snippet(response.body, limit=200)!r}"
        )
    result = payload["result"]
    if isinstance(result, dict):  # a single-record fetch by sys_id
        return [result]
    if not isinstance(result, list):
        raise ResponseError(
            f"unexpected response: 'result' was {type(result).__name__}, "
            "expected a list of records"
        )
    for item in result:
        if not isinstance(item, dict):
            raise ResponseError(
                "unexpected response: 'result' contained a "
                f"{type(item).__name__} where a record object was expected"
            )
    return result


class TableClient:
    """Reads records from one ServiceNow instance's Table API.

    Args:
        credentials: Instance host plus Basic-auth user and password.
        timeout: Per-request socket timeout in seconds.
        max_retries: Retries *after* the first attempt, so the default of 4
            means at most 5 requests for a single page.
        transport: HTTP callable; defaults to the urllib implementation.
            Override it to test without a network.
        sleep: Delay function, injected so tests can assert the backoff
            schedule without actually waiting.
        log: Optional single-argument callable for progress messages. Text is
            redacted before it is handed over.
    """

    def __init__(
        self,
        credentials: Credentials,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE,
        backoff_cap: float = DEFAULT_BACKOFF_CAP,
        max_retry_after: float = DEFAULT_MAX_RETRY_AFTER,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        log: Logger | None = None,
    ) -> None:
        if timeout <= 0:
            raise ConfigError("timeout must be greater than 0")
        if max_retries < 0:
            raise ConfigError("max_retries must not be negative")
        self.credentials = credentials
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.backoff_base = float(backoff_base)
        self.backoff_cap = float(backoff_cap)
        self.max_retry_after = float(max_retry_after)
        self._transport: Transport = transport or urllib_transport
        self._sleep = sleep
        self._log = log

    # -- internals ---------------------------------------------------------

    def _scrub(self, text: str) -> str:
        """Remove the password from any text on its way out of the client."""
        return redact(text, [self.credentials.password])

    def _note(self, message: str) -> None:
        if self._log is not None:
            self._log(self._scrub(message))

    def _headers(self) -> dict[str, str]:
        token = base64.b64encode(
            f"{self.credentials.user}:{self.credentials.password}".encode("utf-8")
        ).decode("ascii")
        return {
            "Accept": "application/json",
            "Authorization": f"Basic {token}",
            "User-Agent": USER_AGENT,
        }

    def _server_detail(self, response: Response) -> str:
        """Pull ServiceNow's own error text out of a failure body, if present."""
        try:
            payload = response.json()
        except ServiceNowError:
            return snippet(response.body)
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                parts = [
                    str(error[key])
                    for key in ("message", "detail")
                    if error.get(key)
                ]
                return snippet(": ".join(parts)) if parts else ""
            if isinstance(error, str) and error.strip():
                return snippet(error)
            # Valid JSON with nothing error-shaped in it: better to say
            # nothing than to echo an opaque fragment of the body.
            return ""
        return snippet(response.body)

    def _api_error(self, response: Response, table: str) -> ApiError:
        """Map a failure status onto an actionable exception."""
        status = response.status
        detail = self._scrub(self._server_detail(response))
        host = self.credentials.host
        user = self.credentials.user
        suffix = f" Server said: {detail}" if detail else ""

        if status == 401:
            return AuthenticationError(
                f"authentication failed for user {user!r} on {host} (HTTP 401). "
                "Check SN_USER and SN_PASS; if the account uses MFA or SSO, "
                "create a dedicated integration user with Basic auth enabled."
                + suffix,
                status=status,
                detail=detail,
            )
        if status == 403:
            return PermissionError_(
                f"user {user!r} is not allowed to read table {table!r} on "
                f"{host} (HTTP 403). The account needs read access to the "
                "table - check its roles and the table ACLs." + suffix,
                status=status,
                detail=detail,
            )
        if status == 404:
            return NotFoundError(
                f"table {table!r} was not found on {host} (HTTP 404). Use the "
                "table's system name rather than its label, for example "
                "'sys_user' instead of 'User'." + suffix,
                status=status,
                detail=detail,
            )
        if status == 429:
            return RateLimitError(
                f"rate limited by {host} (HTTP 429) and retries were "
                "exhausted. Lower --page-size or retry later." + suffix,
                status=status,
                detail=detail,
            )
        if 500 <= status <= 599:
            return ApiError(
                f"{host} returned a server error (HTTP {status}) and retries "
                "were exhausted." + suffix,
                status=status,
                detail=detail,
            )
        return ApiError(
            f"request to {host} failed with HTTP {status}." + suffix,
            status=status,
            detail=detail,
        )

    def _request(self, url: str, table: str) -> Response:
        """GET ``url``, retrying transient failures with exponential backoff."""
        headers = self._headers()
        attempt = 0
        while True:
            try:
                response = self._transport(url, headers, self.timeout)
            except TransportError as exc:
                if attempt >= self.max_retries:
                    raise TransportError(
                        self._scrub(
                            f"{exc} (gave up after {attempt + 1} attempt(s))"
                        )
                    ) from None
                delay = compute_backoff(
                    attempt, base=self.backoff_base, cap=self.backoff_cap
                )
                self._note(f"{exc}; retrying in {delay:g}s")
                self._sleep(delay)
                attempt += 1
                continue

            if is_retryable(response.status) and attempt < self.max_retries:
                delay = parse_retry_after(
                    response.header("Retry-After"), max_delay=self.max_retry_after
                )
                reason = "Retry-After"
                if delay is None:
                    delay = compute_backoff(
                        attempt, base=self.backoff_base, cap=self.backoff_cap
                    )
                    reason = "backoff"
                self._note(
                    f"HTTP {response.status} from the instance; "
                    f"retrying in {delay:g}s ({reason})"
                )
                self._sleep(delay)
                attempt += 1
                continue

            if response.status >= 400:
                raise self._api_error(response, table)
            return response

    def _extract_records(self, response: Response) -> list[dict[str, Any]]:
        """Unwrap the ``{"result": [...]}`` envelope, checking its shape.

        Every :class:`ResponseError` out of here quotes part of the body, and a
        misbehaving instance can echo our own credentials back at us, so the
        message is scrubbed on the way out just like the API-error path.
        """
        try:
            return _parse_records(response)
        except ResponseError as exc:
            raise ResponseError(self._scrub(str(exc))) from None

    # -- public API --------------------------------------------------------

    def fetch_page(
        self,
        table: str,
        *,
        limit: int,
        offset: int = 0,
        query: str | None = None,
        fields: Sequence[str] | None = None,
        display_value: str = "false",
        exclude_reference_link: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch exactly one page of records."""
        table = validate_table(table)
        query_string = build_query(
            limit=limit,
            offset=offset,
            query=query,
            fields=fields,
            display_value=display_value,
            exclude_reference_link=exclude_reference_link,
        )
        url = build_url(self.credentials.host, table, query_string)
        self._note(f"GET {url}")
        response = self._request(url, table)
        records = self._extract_records(response)
        self._note(f"received {len(records)} record(s) at offset {offset}")
        return records

    def iter_records(
        self,
        table: str,
        *,
        query: str | None = None,
        fields: Sequence[str] | None = None,
        display_value: str = "false",
        exclude_reference_link: bool = False,
        page_size: int = DEFAULT_PAGE_SIZE,
        limit: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield records across pages, stopping as soon as the data runs out.

        Termination has three independent exits, and the common cases cost no
        extra request:

        * a page shorter than the one requested is the last page;
        * an empty page ends the walk - this is the case where the total is an
          exact multiple of ``page_size``, so the previous page looked full;
        * once ``limit`` records have been yielded, no further request is made.

        Args:
            page_size: Records requested per HTTP call.
            limit: Maximum records to yield in total; ``None`` means every
                matching record.
        """
        if page_size < 1:
            raise ConfigError("page_size must be at least 1")
        if limit is not None and limit < 0:
            raise ConfigError("limit must not be negative")

        offset = 0
        yielded = 0
        while True:
            if limit is not None:
                remaining = limit - yielded
                if remaining <= 0:
                    return
                request_size = min(page_size, remaining)
            else:
                request_size = page_size

            page = self.fetch_page(
                table,
                limit=request_size,
                offset=offset,
                query=query,
                fields=fields,
                display_value=display_value,
                exclude_reference_link=exclude_reference_link,
            )
            if not page:
                return

            # Guard against an instance that ignores sysparm_limit: never
            # consume more than was asked for, so offsets stay consistent.
            if len(page) > request_size:
                page = page[:request_size]

            for record in page:
                yield record
            yielded += len(page)
            offset += len(page)

            if len(page) < request_size:
                return

    def fetch_all(
        self,
        table: str,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Eagerly collect every record :meth:`iter_records` would yield."""
        return list(self.iter_records(table, **kwargs))


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_TIMEOUT",
    "DISPLAY_VALUE_CHOICES",
    "TableClient",
    "build_query",
    "build_url",
    "validate_table",
]
