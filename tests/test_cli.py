"""End-to-end CLI behaviour, driven through main() with a fake transport."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest

from servicenow_scraper.cli import build_parser, main

from .support import (
    TEST_ENV,
    FakeTransport,
    RecordingSleep,
    json_response,
    make_records,
    page,
)

REFERENCE = {"display_value": "Beth Anglin", "value": "6816f79cc0a8016401c5a33be04be441"}


class CliResult:
    def __init__(self, code: int, stdout: str, stderr: str) -> None:
        self.code = code
        self.stdout = stdout
        self.stderr = stderr


def run_cli(argv, *, transport=None, env=None) -> CliResult:
    """Invoke the CLI in-process, capturing both streams.

    ``redirect_stderr`` also catches argparse's own usage output, which it
    writes to the real ``sys.stderr`` before raising SystemExit.
    """
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(stderr):
        code = main(
            argv,
            env=TEST_ENV if env is None else env,
            stdout=stdout,
            stderr=stderr,
            transport=transport or FakeTransport(),
            sleep=RecordingSleep(),
        )
    return CliResult(code, stdout.getvalue(), stderr.getvalue())


class ParserTests(unittest.TestCase):
    def test_table_argument_is_required(self):
        parser = build_parser()

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args([])

        self.assertEqual(ctx.exception.code, 2)

    def test_defaults(self):
        args = build_parser().parse_args(["incident"])

        self.assertEqual(args.format, "json")
        self.assertEqual(args.display_value, "false")
        self.assertEqual(args.limit, 1000)
        self.assertIsNone(args.output)
        self.assertFalse(args.verbose)


class SuccessfulRunTests(unittest.TestCase):
    def test_json_to_stdout(self):
        transport = FakeTransport(page(make_records(2)))

        result = run_cli(["incident", "--page-size", "10"], transport=transport)

        self.assertEqual(result.code, 0)
        payload = json.loads(result.stdout)
        self.assertEqual([r["number"] for r in payload], ["INC0000000", "INC0000001"])

    def test_csv_to_stdout(self):
        transport = FakeTransport(
            page([{"number": "INC1", "assigned_to": REFERENCE}]),
        )

        result = run_cli(
            ["incident", "--format", "csv", "--page-size", "10"], transport=transport
        )

        self.assertEqual(result.code, 0)
        self.assertEqual(
            list(csv.reader(io.StringIO(result.stdout))),
            [["number", "assigned_to"], ["INC1", "Beth Anglin"]],
        )

    def test_query_and_fields_reach_the_request(self):
        transport = FakeTransport(page(make_records(1)))

        run_cli(
            [
                "incident",
                "--query",
                "active=true^priority=1",
                "--fields",
                "number, state ",
                "--display-value",
                "all",
                "--exclude-reference-link",
                "--page-size",
                "10",
            ],
            transport=transport,
        )

        params = transport.calls[0].params
        self.assertEqual(params["sysparm_query"], "active=true^priority=1")
        self.assertEqual(params["sysparm_fields"], "number,state")
        self.assertEqual(params["sysparm_display_value"], "all")
        self.assertEqual(params["sysparm_exclude_reference_link"], "true")

    def test_limit_zero_means_no_limit(self):
        transport = FakeTransport(
            page(make_records(2, start=0)),
            page(make_records(2, start=2)),
            page([]),
        )

        result = run_cli(
            ["incident", "--limit", "0", "--page-size", "2"], transport=transport
        )

        self.assertEqual(len(json.loads(result.stdout)), 4)

    def test_limit_caps_the_number_of_records(self):
        transport = FakeTransport(page(make_records(3)))

        result = run_cli(["incident", "--limit", "3"], transport=transport)

        self.assertEqual(len(json.loads(result.stdout)), 3)
        self.assertEqual(transport.calls[0].params["sysparm_limit"], "3")

    def test_instance_and_user_flags_override_the_environment(self):
        transport = FakeTransport(page([]))

        run_cli(
            ["incident", "--instance", "otherinst", "--user", "svc.account"],
            transport=transport,
        )

        self.assertTrue(
            transport.calls[0].url.startswith("https://otherinst.service-now.com/")
        )

    def test_timeout_flag_is_passed_to_the_transport(self):
        transport = FakeTransport(page([]))

        run_cli(["incident", "--timeout", "2.5"], transport=transport)

        self.assertEqual(transport.calls[0].timeout, 2.5)

    def test_empty_result_reports_on_stderr_and_succeeds(self):
        result = run_cli(["incident"], transport=FakeTransport(page([])))

        self.assertEqual(result.code, 0)
        self.assertEqual(json.loads(result.stdout), [])
        self.assertIn("no records matched", result.stderr)

    def test_hitting_the_limit_warns_that_the_export_may_be_truncated(self):
        # 3 matching records but --limit 2: the user must be told the file is
        # not the whole result set, or a truncated export reads as complete.
        transport = FakeTransport(page(make_records(2)))

        result = run_cli(["incident", "--limit", "2"], transport=transport)

        self.assertEqual(result.code, 0)
        self.assertEqual(len(json.loads(result.stdout)), 2)
        self.assertIn("stopped at the --limit of 2 record(s)", result.stderr)
        self.assertIn("--limit 0", result.stderr)

    def test_a_short_page_does_not_warn_about_the_limit(self):
        # Fewer records than the cap means the data ran out on its own, so the
        # export is complete and the warning would be noise.
        transport = FakeTransport(page(make_records(2)))

        result = run_cli(["incident", "--limit", "10"], transport=transport)

        self.assertEqual(result.code, 0)
        self.assertNotIn("stopped at the --limit", result.stderr)

    def test_unlimited_run_never_warns_about_the_limit(self):
        transport = FakeTransport(page(make_records(2)), page([]))

        result = run_cli(["incident", "--limit", "0"], transport=transport)

        self.assertEqual(result.code, 0)
        self.assertNotIn("stopped at the --limit", result.stderr)

    def test_verbose_logs_requests_to_stderr_only(self):
        transport = FakeTransport(page(make_records(1)))

        result = run_cli(["incident", "--verbose"], transport=transport)

        self.assertIn("GET https://dev00001.service-now.com/api/now/table/incident", result.stderr)
        self.assertIn("received 1 record(s)", result.stderr)
        self.assertNotIn("GET ", result.stdout)


class FileOutputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def test_csv_file_is_written_and_summarised(self):
        target = self.path("out.csv")
        transport = FakeTransport(
            page([{"number": "INC1", "short_description": 'a, b\nc "d"'}])
        )

        result = run_cli(
            ["incident", "--format", "csv", "--output", target], transport=transport
        )

        self.assertEqual(result.code, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("wrote 1 record(s)", result.stderr)
        with open(target, newline="", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows, [["number", "short_description"], ["INC1", 'a, b\nc "d"']])

    def test_json_file_is_written(self):
        target = self.path("out.json")
        transport = FakeTransport(page(make_records(2)))

        result = run_cli(["incident", "--output", target], transport=transport)

        self.assertEqual(result.code, 0)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)), 2)

    def test_unwritable_path_fails_cleanly(self):
        target = self.path("no_such_dir/out.json")
        transport = FakeTransport(page(make_records(1)))

        result = run_cli(["incident", "--output", target], transport=transport)

        self.assertEqual(result.code, 1)
        self.assertIn("cannot write to", result.stderr)


class FailureTests(unittest.TestCase):
    def test_missing_environment_variables_exit_2_and_name_them(self):
        result = run_cli(["incident"], env={})

        self.assertEqual(result.code, 2)
        for name in ("SN_INSTANCE", "SN_USER", "SN_PASS"):
            self.assertIn(name, result.stderr)

    def test_partially_configured_environment_names_only_what_is_missing(self):
        result = run_cli(["incident"], env={"SN_INSTANCE": "dev1", "SN_USER": "bob"})

        self.assertEqual(result.code, 2)
        self.assertIn("SN_PASS", result.stderr)
        self.assertNotIn("SN_USER,", result.stderr)

    def test_blank_password_is_treated_as_missing(self):
        env = dict(TEST_ENV, SN_PASS="   ")

        result = run_cli(["incident"], env=env)

        self.assertEqual(result.code, 2)
        self.assertIn("SN_PASS", result.stderr)

    def test_invalid_table_name_exits_2(self):
        result = run_cli(["incident/../admin"])

        self.assertEqual(result.code, 2)
        self.assertIn("invalid table name", result.stderr)

    def test_invalid_instance_exits_2(self):
        result = run_cli(["incident"], env=dict(TEST_ENV, SN_INSTANCE="bad host!"))

        self.assertEqual(result.code, 2)
        self.assertIn("SN_INSTANCE", result.stderr)

    def test_api_failure_exits_1_with_an_actionable_message(self):
        transport = FakeTransport(
            json_response({"error": {"message": "Invalid table"}}, status=404)
        )

        result = run_cli(["incident"], transport=transport)

        self.assertEqual(result.code, 1)
        self.assertIn("HTTP 404", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_negative_limit_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli(["incident", "--limit", "-5"])

        self.assertEqual(ctx.exception.code, 2)

    def test_zero_page_size_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli(["incident", "--page-size", "0"])

        self.assertEqual(ctx.exception.code, 2)

    def test_zero_timeout_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli(["incident", "--timeout", "0"])

        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
