"""The password must never leave the process in readable form."""

from __future__ import annotations

import base64
import io
import unittest

from servicenow_scraper.credentials import Credentials
from servicenow_scraper.errors import (
    ApiError,
    ResponseError,
    ServiceNowError,
    TransportError,
)
from servicenow_scraper.redact import MASK, redact, snippet
from servicenow_scraper.transport import Response

from . import support
from .support import (
    FakeTransport,
    RecordingSleep,
    credentials,
    json_response,
    make_client,
    make_records,
    page,
)

SECRET = "s3cret-p@ssw0rd-value"


class RedactFunctionTests(unittest.TestCase):
    def test_replaces_every_occurrence(self):
        self.assertEqual(
            redact(f"{SECRET} and again {SECRET}", [SECRET]), f"{MASK} and again {MASK}"
        )

    def test_ignores_empty_and_missing_secrets(self):
        self.assertEqual(redact("nothing to hide", [None, "", "   "]), "nothing to hide")

    def test_ignores_very_short_secrets(self):
        # Masking a two-character secret would shred unrelated text.
        self.assertEqual(redact("abcabc", ["ab"]), "abcabc")

    def test_longer_secrets_are_masked_first(self):
        self.assertEqual(redact("prefix-suffix", ["prefix", "prefix-suffix"]), MASK)

    def test_empty_text_is_returned_unchanged(self):
        self.assertEqual(redact("", [SECRET]), "")


class SnippetTests(unittest.TestCase):
    def test_collapses_whitespace_to_one_line(self):
        self.assertEqual(snippet(b"a\n  b\t c\n"), "a b c")

    def test_truncates_long_text(self):
        result = snippet("y" * 1000, limit=50)
        self.assertEqual(len(result), 50)
        self.assertTrue(result.endswith("…"))

    def test_undecodable_bytes_do_not_raise(self):
        self.assertIsInstance(snippet(b"\xff\xfe\x00"), str)


class CredentialsRepresentationTests(unittest.TestCase):
    def test_repr_masks_the_password(self):
        creds = Credentials(host="dev1.service-now.com", user="bob", password=SECRET)

        self.assertNotIn(SECRET, repr(creds))
        self.assertIn("password=***", repr(creds))

    def test_str_masks_the_password(self):
        creds = Credentials(host="dev1.service-now.com", user="bob", password=SECRET)

        self.assertNotIn(SECRET, str(creds))

    def test_format_masks_the_password(self):
        creds = Credentials(host="dev1.service-now.com", user="bob", password=SECRET)

        self.assertNotIn(SECRET, f"{creds}")


class ClientRedactionTests(unittest.TestCase):
    def test_password_is_sent_only_in_the_authorization_header(self):
        transport = FakeTransport(page(make_records(1)))
        client = make_client(transport, password=SECRET)

        client.fetch_all("incident")

        call = transport.calls[0]
        self.assertNotIn(SECRET, call.url)
        expected = base64.b64encode(
            f"{support.TEST_USER}:{SECRET}".encode("utf-8")
        ).decode("ascii")
        self.assertEqual(call.headers["Authorization"], f"Basic {expected}")

    def test_server_error_body_echoing_the_password_is_redacted(self):
        transport = FakeTransport(
            json_response(
                {"error": {"message": f"login failed for {SECRET}"}}, status=401
            )
        )
        client = make_client(transport, password=SECRET)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertNotIn(SECRET, ctx.exception.detail)
        self.assertIn(MASK, str(ctx.exception))

    def test_success_body_echoing_the_password_is_redacted(self):
        # A 200 whose JSON has no 'result' key: the message quotes the body, so
        # an instance that echoes our credentials back must not reach stderr.
        transport = FakeTransport(
            json_response({"echo": f"creds={SECRET}"})
        )
        client = make_client(transport, password=SECRET)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertIn(MASK, str(ctx.exception))

    def test_non_json_body_echoing_the_password_is_redacted(self):
        # The same leak by a different route: a 200 that is not JSON at all,
        # which is what an SSO login page looks like.
        transport = FakeTransport(
            Response(
                status=200,
                headers={"content-type": "text/html"},
                body=f"<html>login failed for {SECRET}</html>".encode("utf-8"),
            )
        )
        client = make_client(transport, password=SECRET)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertIn(MASK, str(ctx.exception))

    def test_transport_error_mentioning_the_password_is_redacted(self):
        transport = FakeTransport(
            TransportError(f"proxy rejected credentials {SECRET}")
        )
        client = make_client(transport, password=SECRET, max_retries=0)

        with self.assertRaises(TransportError) as ctx:
            client.fetch_all("incident")

        self.assertNotIn(SECRET, str(ctx.exception))

    def test_verbose_log_never_contains_the_password(self):
        lines: list[str] = []
        transport = FakeTransport(
            TransportError(f"handshake failed using {SECRET}"),
            json_response({"error": {"message": SECRET}}, status=503),
            page(make_records(1)),
        )
        client = make_client(
            transport,
            sleep=RecordingSleep(),
            password=SECRET,
            max_retries=3,
            log=lines.append,
        )

        client.fetch_all("incident")

        self.assertTrue(lines)
        for line in lines:
            self.assertNotIn(SECRET, line)

    def test_cli_stderr_never_contains_the_password(self):
        from servicenow_scraper.cli import main

        env = dict(support.TEST_ENV, SN_PASS=SECRET)
        transport = FakeTransport(
            json_response({"error": {"message": f"bad password {SECRET}"}}, status=401)
        )
        stdout, stderr = io.StringIO(), io.StringIO()

        code = main(
            ["incident", "--verbose"],
            env=env,
            stdout=stdout,
            stderr=stderr,
            transport=transport,
            sleep=RecordingSleep(),
        )

        self.assertEqual(code, 1)
        self.assertNotIn(SECRET, stderr.getvalue())
        self.assertNotIn(SECRET, stdout.getvalue())
        self.assertIn(MASK, stderr.getvalue())

    def test_traceback_of_a_client_error_carries_no_password(self):
        import traceback

        transport = FakeTransport(TransportError(f"tls error for {SECRET}"))
        client = make_client(transport, password=SECRET, max_retries=0)

        try:
            client.fetch_all("incident")
        except ServiceNowError:
            text = traceback.format_exc()
        else:  # pragma: no cover - the call above always raises
            self.fail("expected a ServiceNowError")

        self.assertNotIn(SECRET, text)


if __name__ == "__main__":
    unittest.main()
