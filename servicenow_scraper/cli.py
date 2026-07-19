"""Command line interface for the ServiceNow Table API client."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from typing import Callable, Iterator, Mapping, Sequence, TextIO

from . import __version__
from .client import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_PAGE_SIZE,
    DEFAULT_TIMEOUT,
    DISPLAY_VALUE_CHOICES,
    TableClient,
    Transport,
)
from .credentials import ENV_INSTANCE, ENV_PASSWORD, ENV_USER, Credentials
from .errors import ConfigError, ServiceNowError
from .output import write_csv, write_json

PROGRAM = "sn-table"

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

EPILOG = f"""\
credentials are read from the environment:
  {ENV_INSTANCE}   instance name or hostname, e.g. dev12345
  {ENV_USER}       username for Basic authentication
  {ENV_PASSWORD}       password (this is the only way to supply it; there is
                deliberately no --password flag, because command lines are
                visible to other users via ps and land in shell history)

examples:
  # every active incident, as JSON on stdout
  {PROGRAM} incident --query 'active=true'

  # selected columns to a CSV file, with human-readable reference values
  {PROGRAM} incident -q 'active=true^priority=1' \\
      --fields number,short_description,assigned_to,sys_updated_on \\
      --display-value all --format csv --output p1.csv

  # first 10 users, watching the request flow on stderr
  {PROGRAM} sys_user --limit 10 --verbose
"""


def build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser."""
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description=(
            "Export records from a ServiceNow table via the Table REST API. "
            "Handles pagination, retries and CSV flattening; depends on "
            "nothing outside the Python standard library."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "table",
        help="table system name, e.g. incident, sys_user, change_request",
    )
    parser.add_argument(
        "-q",
        "--query",
        help="encoded sysparm_query, e.g. 'active=true^priority=1'",
    )
    parser.add_argument(
        "-f",
        "--fields",
        help="comma-separated list of fields to return (default: all fields)",
    )
    parser.add_argument(
        "--display-value",
        choices=DISPLAY_VALUE_CHOICES,
        default="false",
        help=(
            "sysparm_display_value: 'false' returns raw values and sys_ids, "
            "'true' returns display text, 'all' returns both "
            "(default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--exclude-reference-link",
        action="store_true",
        help="omit the API 'link' member from reference fields",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=int,
        default=1000,
        metavar="N",
        help="maximum records to fetch; 0 means no limit (default: %(default)s)",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        metavar="N",
        help="records requested per API call (default: %(default)s)",
    )
    parser.add_argument(
        "--format",
        choices=("json", "csv"),
        default="json",
        help="output format (default: %(default)s)",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="PATH",
        help="write to PATH instead of stdout",
    )
    parser.add_argument(
        "--instance",
        help=f"override ${ENV_INSTANCE}",
    )
    parser.add_argument(
        "--user",
        help=f"override ${ENV_USER}",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help="per-request timeout (default: %(default)s)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_MAX_RETRIES,
        metavar="N",
        help=(
            "retries after a failed attempt, for HTTP 429/5xx and network "
            "errors (default: %(default)s)"
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="log requests and retries to stderr (never prints the password)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _validate(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Reject argument combinations argparse cannot express itself."""
    if args.limit < 0:
        parser.error("--limit must be 0 (no limit) or a positive number")
    if args.page_size < 1:
        parser.error("--page-size must be at least 1")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than 0")
    if args.retries < 0:
        parser.error("--retries must not be negative")


def _resolve_credentials(
    args: argparse.Namespace, env: Mapping[str, str]
) -> Credentials:
    """Merge --instance/--user overrides onto the environment."""
    merged = dict(env)
    if args.instance:
        merged[ENV_INSTANCE] = args.instance
    if args.user:
        merged[ENV_USER] = args.user
    return Credentials.from_env(merged)


@contextlib.contextmanager
def _open_output(path: str | None, stdout: TextIO) -> Iterator[TextIO]:
    """Yield the destination stream, opening ``path`` if one was given.

    ``newline=""`` is required for correct CSV quoting of embedded newlines.
    """
    if path is None:
        yield stdout
        return
    try:
        handle = open(path, "w", encoding="utf-8", newline="")
    except OSError as exc:
        raise ServiceNowError(
            f"cannot write to {path!r}: {exc.strerror or exc}"
        ) from None
    try:
        yield handle
    finally:
        handle.close()


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    transport: Transport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    """Run the CLI and return a process exit status.

    The stream, environment and transport parameters exist so the whole
    command can be driven in tests without a network or a subprocess.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate(parser, args)

    environ = os.environ if env is None else env
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    def log(message: str) -> None:
        print(f"{PROGRAM}: {message}", file=err)

    try:
        credentials = _resolve_credentials(args, environ)
        client_kwargs = {}
        if transport is not None:
            client_kwargs["transport"] = transport
        if sleep is not None:
            client_kwargs["sleep"] = sleep
        client = TableClient(
            credentials,
            timeout=args.timeout,
            max_retries=args.retries,
            log=log if args.verbose else None,
            **client_kwargs,
        )
        fields = (
            [part.strip() for part in args.fields.split(",") if part.strip()]
            if args.fields
            else None
        )
        records = client.fetch_all(
            args.table,
            query=args.query,
            fields=fields,
            display_value=args.display_value,
            exclude_reference_link=args.exclude_reference_link,
            page_size=args.page_size,
            limit=args.limit or None,
        )
        with _open_output(args.output, out) as stream:
            if args.format == "csv":
                written = write_csv(records, stream)
            else:
                written = write_json(records, stream)
        if args.output:
            print(
                f"{PROGRAM}: wrote {written} record(s) to {args.output}",
                file=err,
            )
        elif not records:
            print(f"{PROGRAM}: no records matched", file=err)
        if args.limit and written == args.limit:
            # The walk stopped because it hit the cap, not because the data ran
            # out. Without this the user cannot tell a complete export from a
            # truncated one. Saying "there may be more" keeps the message true
            # in the case where the total happens to equal the limit exactly.
            print(
                f"{PROGRAM}: stopped at the --limit of {args.limit} record(s); "
                "there may be more - pass --limit 0 to fetch everything",
                file=err,
            )
        return EXIT_OK
    except ConfigError as exc:
        print(f"{PROGRAM}: {exc}", file=err)
        return EXIT_USAGE
    except ServiceNowError as exc:
        print(f"{PROGRAM}: error: {exc}", file=err)
        return EXIT_FAILURE
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        print(f"{PROGRAM}: interrupted", file=err)
        return EXIT_INTERRUPTED
    except BrokenPipeError:  # pragma: no cover - depends on downstream reader
        # A closed downstream pipe (`| head`) is a normal end, not a failure.
        with contextlib.suppress(OSError):
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        return EXIT_OK


def run() -> None:  # pragma: no cover - thin console-script wrapper
    """Console-script entry point."""
    sys.exit(main())


__all__ = ["build_parser", "main", "run"]
