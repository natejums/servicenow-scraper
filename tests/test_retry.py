"""Retry policy: what gets retried, and exactly how long the client waits."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from servicenow_scraper.errors import ApiError, RedirectRefused, TransportError
from servicenow_scraper.retry import (
    compute_backoff,
    is_retryable,
    parse_retry_after,
)

from .support import (
    FakeTransport,
    RecordingSleep,
    json_response,
    make_client,
    make_records,
    page,
)


class RetryableStatusTests(unittest.TestCase):
    def test_rate_limit_and_server_errors_are_retryable(self):
        for status in (429, 500, 502, 503, 504, 599):
            with self.subTest(status=status):
                self.assertTrue(is_retryable(status))

    def test_success_and_client_errors_are_not_retryable(self):
        for status in (200, 201, 400, 401, 403, 404, 409, 422):
            with self.subTest(status=status):
                self.assertFalse(is_retryable(status))


class BackoffScheduleTests(unittest.TestCase):
    def test_default_schedule_doubles(self):
        self.assertEqual(
            [compute_backoff(n) for n in range(6)], [0.5, 1.0, 2.0, 4.0, 8.0, 16.0]
        )

    def test_schedule_is_capped(self):
        self.assertEqual(compute_backoff(10, base=1.0, cap=30.0), 30.0)
        self.assertEqual(compute_backoff(100, base=1.0, cap=30.0), 30.0)

    def test_custom_base(self):
        self.assertEqual([compute_backoff(n, base=2.0) for n in range(3)], [2.0, 4.0, 8.0])

    def test_invalid_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            compute_backoff(-1)
        with self.assertRaises(ValueError):
            compute_backoff(0, base=0)


class RetryAfterParsingTests(unittest.TestCase):
    def test_delay_seconds(self):
        self.assertEqual(parse_retry_after("12"), 12.0)
        self.assertEqual(parse_retry_after("  7 "), 7.0)
        self.assertEqual(parse_retry_after("0"), 0.0)

    def test_http_date_becomes_a_relative_delay(self):
        now = datetime(2026, 7, 18, 12, 0, 0, tzinfo=timezone.utc)
        later = now + timedelta(seconds=30)
        header = later.strftime("%a, %d %b %Y %H:%M:%S GMT")

        self.assertEqual(parse_retry_after(header, now=now), 30.0)

    def test_http_date_in_the_past_means_retry_immediately(self):
        now = datetime(2026, 7, 18, 12, 0, 0, tzinfo=timezone.utc)
        header = (now - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")

        self.assertEqual(parse_retry_after(header, now=now), 0.0)

    def test_result_is_clamped_to_max_delay(self):
        self.assertEqual(parse_retry_after("3600"), 60.0)
        self.assertEqual(parse_retry_after("3600", max_delay=5), 5.0)

    def test_negative_delay_seconds_are_floored_at_zero(self):
        self.assertEqual(parse_retry_after("-10"), 0.0)

    def test_unparseable_values_return_none(self):
        for value in (None, "", "   ", "soon", "12.5x", "Mon, 99 Xyz"):
            with self.subTest(value=value):
                self.assertIsNone(parse_retry_after(value))


class ClientRetryTests(unittest.TestCase):
    def test_server_error_is_retried_with_exponential_backoff(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            json_response({}, status=500),
            json_response({}, status=503),
            page(make_records(1)),
        )
        client = make_client(transport, sleep=sleeps, max_retries=4)

        records = client.fetch_all("incident")

        self.assertEqual(len(records), 1)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(sleeps.delays, [0.5, 1.0])

    def test_retry_after_header_overrides_the_backoff_schedule(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            json_response({}, status=429, headers={"Retry-After": "9"}),
            page(make_records(1)),
        )
        client = make_client(transport, sleep=sleeps)

        client.fetch_all("incident")

        self.assertEqual(sleeps.delays, [9.0])

    def test_retry_after_header_is_matched_case_insensitively(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            json_response({}, status=429, headers={"retry-after": "3"}),
            page(make_records(1)),
        )
        client = make_client(transport, sleep=sleeps)

        client.fetch_all("incident")

        self.assertEqual(sleeps.delays, [3.0])

    def test_absurd_retry_after_is_capped(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            json_response({}, status=429, headers={"Retry-After": "86400"}),
            page(make_records(1)),
        )
        client = make_client(transport, sleep=sleeps, max_retry_after=20)

        client.fetch_all("incident")

        self.assertEqual(sleeps.delays, [20.0])

    def test_unparseable_retry_after_falls_back_to_backoff(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            json_response({}, status=429, headers={"Retry-After": "whenever"}),
            page(make_records(1)),
        )
        client = make_client(transport, sleep=sleeps)

        client.fetch_all("incident")

        self.assertEqual(sleeps.delays, [0.5])

    def test_client_errors_are_not_retried(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(json_response({}, status=400))
        client = make_client(transport, sleep=sleeps)

        with self.assertRaises(ApiError):
            client.fetch_all("incident")

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps.delays, [])

    def test_retries_are_exhausted_then_the_error_surfaces(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(*[json_response({}, status=503) for _ in range(3)])
        client = make_client(transport, sleep=sleeps, max_retries=2)

        with self.assertRaises(ApiError) as ctx:
            client.fetch_all("incident")

        self.assertEqual(ctx.exception.status, 503)
        # max_retries=2 means one initial attempt plus two retries.
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(sleeps.delays, [0.5, 1.0])

    def test_network_errors_are_retried(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            TransportError("connection reset by peer"),
            TransportError("request timed out after 30s"),
            page(make_records(2)),
        )
        client = make_client(transport, sleep=sleeps, max_retries=3)

        self.assertEqual(len(client.fetch_all("incident")), 2)
        self.assertEqual(sleeps.delays, [0.5, 1.0])

    def test_persistent_network_error_reports_the_attempt_count(self):
        transport = FakeTransport(*[TransportError("name resolution failed")] * 3)
        client = make_client(transport, max_retries=2)

        with self.assertRaises(TransportError) as ctx:
            client.fetch_all("incident")

        message = str(ctx.exception)
        self.assertIn("name resolution failed", message)
        self.assertIn("gave up after 3 attempt(s)", message)

    def test_a_refused_redirect_is_not_retried(self):
        # Refusing an off-host redirect is a policy decision with a fixed
        # outcome, so retrying it would only sleep and re-hit the SSO endpoint.
        sleeps = RecordingSleep()
        transport = FakeTransport(
            RedirectRefused("refusing to follow HTTP 302 redirect to a "
                            "different host or scheme ('login.example')")
        )
        client = make_client(transport, sleep=sleeps, max_retries=4)

        with self.assertRaises(RedirectRefused) as ctx:
            client.fetch_all("incident")

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps.delays, [])
        # No "gave up after N attempt(s)": nothing was attempted twice.
        self.assertNotIn("attempt(s)", str(ctx.exception))

    def test_zero_retries_fails_on_the_first_attempt(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(json_response({}, status=500))
        client = make_client(transport, sleep=sleeps, max_retries=0)

        with self.assertRaises(ApiError):
            client.fetch_all("incident")

        self.assertEqual(transport.call_count, 1)
        self.assertEqual(sleeps.delays, [])

    def test_retry_happens_per_page_not_per_run(self):
        sleeps = RecordingSleep()
        transport = FakeTransport(
            page(make_records(1, start=0)),
            json_response({}, status=502),
            page(make_records(1, start=1)),
            page([]),
        )
        client = make_client(transport, sleep=sleeps, max_retries=2)

        records = client.fetch_all("incident", page_size=1)

        self.assertEqual(len(records), 2)
        self.assertEqual(sleeps.delays, [0.5])


if __name__ == "__main__":
    unittest.main()
