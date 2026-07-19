"""A zero-dependency ServiceNow Table API client.

Typical use as a library:

    from servicenow_scraper import Credentials, TableClient

    client = TableClient(Credentials.from_env())
    for record in client.iter_records("incident", query="active=true"):
        print(record["number"])

Everything here runs on the Python standard library alone.
"""

from __future__ import annotations

__version__ = "1.0.0"

from .client import TableClient, build_query, build_url, validate_table
from .credentials import Credentials, normalize_host
from .errors import (
    ApiError,
    AuthenticationError,
    ConfigError,
    NotFoundError,
    PermissionError_,
    RateLimitError,
    RedirectRefused,
    ResponseError,
    ServiceNowError,
    TransportError,
)
from .output import collect_fieldnames, flatten_value, write_csv, write_json
from .transport import Response

__all__ = [
    "ApiError",
    "AuthenticationError",
    "ConfigError",
    "Credentials",
    "NotFoundError",
    "PermissionError_",
    "RateLimitError",
    "RedirectRefused",
    "Response",
    "ResponseError",
    "ServiceNowError",
    "TableClient",
    "TransportError",
    "__version__",
    "build_query",
    "build_url",
    "collect_fieldnames",
    "flatten_value",
    "normalize_host",
    "validate_table",
    "write_csv",
    "write_json",
]
