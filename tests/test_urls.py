"""URL and query-string construction."""

from __future__ import annotations

import unittest
import urllib.parse
import urllib.request

from servicenow_scraper.client import build_query, build_url, validate_table
from servicenow_scraper.credentials import normalize_host
from servicenow_scraper.errors import ConfigError, RedirectRefused, TransportError
from servicenow_scraper.transport import _SafeRedirectHandler, is_safe_redirect


class NormalizeHostTests(unittest.TestCase):
    def test_short_name_gets_the_service_now_domain(self):
        self.assertEqual(normalize_host("dev12345"), "dev12345.service-now.com")

    def test_full_hostname_is_left_alone(self):
        self.assertEqual(
            normalize_host("acme.service-now.com"), "acme.service-now.com"
        )

    def test_custom_domain_is_preserved(self):
        self.assertEqual(normalize_host("now.internal.acme.io"), "now.internal.acme.io")

    def test_scheme_and_path_are_stripped(self):
        self.assertEqual(
            normalize_host("https://acme.service-now.com/nav_to.do?uri=x"),
            "acme.service-now.com",
        )

    def test_trailing_slash_is_stripped(self):
        self.assertEqual(normalize_host("https://acme.service-now.com/"), "acme.service-now.com")

    def test_result_is_lowercased(self):
        self.assertEqual(normalize_host("ACME.Service-Now.com"), "acme.service-now.com")

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(normalize_host("  dev12345\n"), "dev12345.service-now.com")

    def test_empty_value_is_rejected(self):
        with self.assertRaises(ConfigError):
            normalize_host("   ")

    def test_embedded_credentials_are_rejected(self):
        with self.assertRaises(ConfigError):
            normalize_host("user:pass@acme.service-now.com")

    def test_port_is_rejected(self):
        with self.assertRaises(ConfigError):
            normalize_host("acme.service-now.com:8443")

    def test_hostile_characters_are_rejected(self):
        for value in ("acme .com", "-acme.com", "acme..com", "acme_x.com", "*.com"):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    normalize_host(value)

    def test_query_only_value_is_rejected(self):
        with self.assertRaises(ConfigError):
            normalize_host("?foo=bar")


class ValidateTableTests(unittest.TestCase):
    def test_accepts_normal_table_names(self):
        for name in ("incident", "sys_user", "change_request", "u_custom_2"):
            with self.subTest(name=name):
                self.assertEqual(validate_table(name), name)

    def test_strips_whitespace(self):
        self.assertEqual(validate_table("  incident "), "incident")

    def test_rejects_empty_name(self):
        with self.assertRaises(ConfigError):
            validate_table("")

    def test_rejects_path_traversal(self):
        with self.assertRaises(ConfigError) as ctx:
            validate_table("incident/../../admin")
        self.assertIn("invalid table name", str(ctx.exception))

    def test_rejects_query_injection(self):
        for name in ("incident?sysparm_limit=1", "incident&x=1", "in cident"):
            with self.subTest(name=name):
                with self.assertRaises(ConfigError):
                    validate_table(name)


class BuildQueryTests(unittest.TestCase):
    def test_minimal_query_carries_paging_and_display_value(self):
        self.assertEqual(
            build_query(limit=100),
            "sysparm_display_value=false&sysparm_limit=100&sysparm_offset=0",
        )

    def test_parameter_order_is_stable(self):
        query = build_query(
            limit=10,
            offset=20,
            query="active=true",
            fields=["number", "state"],
            display_value="all",
            exclude_reference_link=True,
        )
        names = [name for name, _ in urllib.parse.parse_qsl(query)]
        self.assertEqual(
            names,
            [
                "sysparm_query",
                "sysparm_fields",
                "sysparm_display_value",
                "sysparm_exclude_reference_link",
                "sysparm_limit",
                "sysparm_offset",
            ],
        )

    def test_encoded_query_operators_are_percent_escaped(self):
        query = build_query(limit=1, query="active=true^priority=1")
        self.assertIn("sysparm_query=active%3Dtrue%5Epriority%3D1", query)
        params = dict(urllib.parse.parse_qsl(query))
        self.assertEqual(params["sysparm_query"], "active=true^priority=1")

    def test_fields_are_joined_with_commas_and_trimmed(self):
        query = build_query(limit=1, fields=[" number ", "state", "", "  "])
        params = dict(urllib.parse.parse_qsl(query))
        self.assertEqual(params["sysparm_fields"], "number,state")

    def test_empty_field_list_omits_the_parameter(self):
        self.assertNotIn("sysparm_fields", build_query(limit=1, fields=[]))
        self.assertNotIn("sysparm_fields", build_query(limit=1, fields=["", " "]))

    def test_reference_link_parameter_is_opt_in(self):
        self.assertNotIn("sysparm_exclude_reference_link", build_query(limit=1))

    def test_rejects_bad_limit_offset_and_display_value(self):
        with self.assertRaises(ConfigError):
            build_query(limit=0)
        with self.assertRaises(ConfigError):
            build_query(limit=10, offset=-1)
        with self.assertRaises(ConfigError):
            build_query(limit=10, display_value="yes")


class BuildUrlTests(unittest.TestCase):
    def test_builds_an_https_table_api_url(self):
        url = build_url("dev1.service-now.com", "incident", "sysparm_limit=5")
        self.assertEqual(
            url, "https://dev1.service-now.com/api/now/table/incident?sysparm_limit=5"
        )

    def test_omits_the_question_mark_when_there_is_no_query(self):
        self.assertEqual(
            build_url("dev1.service-now.com", "incident"),
            "https://dev1.service-now.com/api/now/table/incident",
        )

    def test_validates_the_table_name(self):
        with self.assertRaises(ConfigError):
            build_url("dev1.service-now.com", "../secrets")


class SafeRedirectTests(unittest.TestCase):
    BASE = "https://dev1.service-now.com/api/now/table/incident"

    def test_same_host_https_redirect_is_allowed(self):
        self.assertTrue(
            is_safe_redirect(self.BASE, "https://dev1.service-now.com/api/now/v2/x")
        )

    def test_relative_redirect_is_allowed(self):
        self.assertTrue(is_safe_redirect(self.BASE, "//dev1.service-now.com/other"))

    def test_downgrade_to_http_is_refused(self):
        self.assertFalse(
            is_safe_redirect(self.BASE, "http://dev1.service-now.com/api")
        )

    def test_different_host_is_refused(self):
        self.assertFalse(is_safe_redirect(self.BASE, "https://evil.example/api"))

    def test_case_differences_in_host_still_match(self):
        self.assertTrue(
            is_safe_redirect(self.BASE, "https://DEV1.Service-Now.com/api")
        )

    def test_non_http_scheme_is_refused(self):
        self.assertFalse(is_safe_redirect(self.BASE, "file:///etc/passwd"))

    def test_handler_raises_the_non_retryable_type(self):
        # The type matters as much as the refusal: TransportError would send
        # the client into four pointless retries against an SSO endpoint.
        handler = _SafeRedirectHandler()
        request = urllib.request.Request(self.BASE)

        with self.assertRaises(RedirectRefused) as ctx:
            handler.redirect_request(
                request, None, 302, "Found", {},
                "https://login.microsoftonline.com/sso",
            )

        self.assertNotIsInstance(ctx.exception, TransportError)
        self.assertIn("login.microsoftonline.com", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
