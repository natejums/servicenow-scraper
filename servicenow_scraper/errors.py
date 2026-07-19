"""Exception hierarchy for the ServiceNow Table API client.

Every exception raised by this package derives from :class:`ServiceNowError`,
so a caller can wrap the whole library in a single ``except`` clause.

None of these exceptions ever carry the account password: the client scrubs
message text through :func:`servicenow_scraper.redact.redact` before raising.
"""

from __future__ import annotations


class ServiceNowError(Exception):
    """Base class for every error raised by this package."""


class ConfigError(ServiceNowError):
    """Invalid or missing configuration (credentials, table name, host)."""


class TransportError(ServiceNowError):
    """The request never produced an HTTP response (DNS, TCP, TLS, timeout)."""


class RedirectRefused(ServiceNowError):
    """The instance redirected somewhere the credentials must not follow.

    Deliberately *not* a :class:`TransportError`: refusing a redirect is a
    policy decision with a fixed outcome, so retrying it would waste the user's
    time on a result that cannot change. It almost always means the instance is
    behind an SSO portal that does not accept Basic authentication.
    """


class ResponseError(ServiceNowError):
    """A response arrived but its body was not the JSON envelope we expect."""


class ApiError(ServiceNowError):
    """The API returned a non-success HTTP status.

    Attributes:
        status: HTTP status code.
        detail: Server-supplied detail text, already redacted. May be empty.
    """

    def __init__(self, message: str, *, status: int, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class AuthenticationError(ApiError):
    """HTTP 401 - the instance rejected the supplied username/password."""


class PermissionError_(ApiError):
    """HTTP 403 - authenticated, but not authorised to read this table."""


class NotFoundError(ApiError):
    """HTTP 404 - no such table (or the API path is wrong)."""


class RateLimitError(ApiError):
    """HTTP 429 - rate limited, and retries were exhausted."""


__all__ = [
    "ApiError",
    "AuthenticationError",
    "ConfigError",
    "NotFoundError",
    "PermissionError_",
    "RateLimitError",
    "RedirectRefused",
    "ResponseError",
    "ServiceNowError",
    "TransportError",
]
