"""Failure statuses map to specific, actionable exceptions."""

from __future__ import annotations

import unittest

from servicenow_scraper.errors import (
    ApiError,
    AuthenticationError,
    NotFoundError,
    PermissionError_,
    RateLimitError,
    ResponseError,
)
from servicenow_scraper.transport import Response

from .support import FakeTransport, json_response, make_client


def sn_error(message: str, detail: str = "") -> dict:
    """The error envelope ServiceNow actually returns."""
    body = {"error": {"message": message}, "status": "failure"}
    if detail:
        body["error"]["detail"] = detail
    return body


class StatusMappingTests(unittest.TestCase):
    def test_401_names_the_user_and_the_variables_to_check(self):
        transport = FakeTransport(
            json_response(sn_error("User Not Authenticated"), status=401)
        )
        client = make_client(transport)

        with self.assertRaises(AuthenticationError) as ctx:
            client.fetch_all("incident")

        message = str(ctx.exception)
        self.assertIn("HTTP 401", message)
        self.assertIn("api.reader", message)
        self.assertIn("SN_PASS", message)
        self.assertEqual(ctx.exception.status, 401)
        self.assertIn("User Not Authenticated", ctx.exception.detail)

    def test_403_names_the_table_and_points_at_acls(self):
        transport = FakeTransport(
            json_response(sn_error("Insufficient rights"), status=403)
        )
        client = make_client(transport)

        with self.assertRaises(PermissionError_) as ctx:
            client.fetch_all("sys_user")

        message = str(ctx.exception)
        self.assertIn("sys_user", message)
        self.assertIn("HTTP 403", message)
        self.assertIn("ACL", message)

    def test_404_suggests_using_the_system_name(self):
        transport = FakeTransport(json_response(sn_error("Invalid table"), status=404))
        client = make_client(transport)

        with self.assertRaises(NotFoundError) as ctx:
            client.fetch_all("Incidents")

        message = str(ctx.exception)
        self.assertIn("'Incidents'", message)
        self.assertIn("HTTP 404", message)
        self.assertIn("sys_user", message)

    def test_429_after_exhausted_retries_is_a_rate_limit_error(self):
        transport = FakeTransport(*[json_response({}, status=429) for _ in range(3)])
        client = make_client(transport, max_retries=2)

        with self.assertRaises(RateLimitError) as ctx:
            client.fetch_all("incident")

        self.assertIn("--page-size", str(ctx.exception))

    def test_500_after_exhausted_retries_reports_the_status(self):
        transport = FakeTransport(*[json_response({}, status=500) for _ in range(2)])
        client = make_client(transport, max_retries=1)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertIn("HTTP 500", str(ctx.exception))

    def test_unmapped_status_still_produces_a_clear_error(self):
        transport = FakeTransport(json_response({}, status=418))
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertIn("HTTP 418", str(ctx.exception))

    def test_server_detail_is_appended_when_present(self):
        transport = FakeTransport(
            json_response(
                sn_error("Invalid query", "Unknown field 'nope'"), status=400
            )
        )
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertIn("Invalid query: Unknown field 'nope'", str(ctx.exception))

    def test_json_body_without_error_details_adds_no_noise(self):
        transport = FakeTransport(json_response({"ok": False}, status=400))
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertNotIn("Server said", str(ctx.exception))

    def test_non_json_error_body_is_summarised(self):
        transport = FakeTransport(
            Response(status=502, headers={}, body=b"<html>\n  <h1>Bad Gateway</h1>\n")
        )
        client = make_client(transport, max_retries=0)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        message = str(ctx.exception)
        self.assertIn("Bad Gateway", message)
        self.assertNotIn("\n", message)

    def test_long_error_bodies_are_truncated(self):
        transport = FakeTransport(
            Response(status=400, headers={}, body=b"x" * 5000)
        )
        client = make_client(transport)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertLess(len(str(ctx.exception)), 700)


class MalformedResponseTests(unittest.TestCase):
    def test_html_login_page_instead_of_json_is_explained(self):
        transport = FakeTransport(
            Response(status=200, headers={}, body=b"<!DOCTYPE html><title>Login</title>")
        )
        client = make_client(transport)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertIn("not valid JSON", str(ctx.exception))

    def test_missing_result_key_is_reported(self):
        transport = FakeTransport(json_response({"records": []}))
        client = make_client(transport)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertIn("no 'result' key", str(ctx.exception))

    def test_result_of_the_wrong_type_is_reported(self):
        transport = FakeTransport(json_response({"result": "nope"}))
        client = make_client(transport)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertIn("expected a list of records", str(ctx.exception))

    def test_non_object_record_is_reported(self):
        transport = FakeTransport(json_response({"result": [{"a": 1}, "oops"]}))
        client = make_client(transport)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertIn("record object was expected", str(ctx.exception))

    def test_invalid_utf8_body_is_reported(self):
        transport = FakeTransport(Response(status=200, headers={}, body=b"\xff\xfe"))
        client = make_client(transport)

        with self.assertRaises(ResponseError) as ctx:
            client.fetch_all("incident")

        self.assertIn("not valid UTF-8", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
