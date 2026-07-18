"""CSV flattening and JSON serialisation."""

from __future__ import annotations

import csv
import io
import json
import unittest

from servicenow_scraper.output import (
    collect_fieldnames,
    flatten_value,
    write_csv,
    write_json,
)

REFERENCE = {
    "link": "https://dev1.service-now.com/api/now/table/sys_user/6816f79cc0a8016401c5a33be04be441",
    "value": "6816f79cc0a8016401c5a33be04be441",
}
REFERENCE_WITH_DISPLAY = {
    "display_value": "Beth Anglin",
    "value": "6816f79cc0a8016401c5a33be04be441",
}


def parse_csv(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


class FlattenValueTests(unittest.TestCase):
    def test_plain_scalars_pass_through(self):
        self.assertEqual(flatten_value("INC0010001"), "INC0010001")
        self.assertEqual(flatten_value(42), "42")
        self.assertEqual(flatten_value(1.5), "1.5")

    def test_none_becomes_an_empty_cell(self):
        self.assertEqual(flatten_value(None), "")

    def test_booleans_use_the_servicenow_spelling(self):
        self.assertEqual(flatten_value(True), "true")
        self.assertEqual(flatten_value(False), "false")

    def test_reference_field_flattens_to_its_sys_id(self):
        self.assertEqual(flatten_value(REFERENCE), REFERENCE["value"])

    def test_reference_field_prefers_the_display_value(self):
        self.assertEqual(flatten_value(REFERENCE_WITH_DISPLAY), "Beth Anglin")

    def test_empty_display_value_falls_back_to_the_raw_value(self):
        self.assertEqual(flatten_value({"display_value": "", "value": "abc123"}), "abc123")

    def test_unset_reference_field_flattens_to_empty(self):
        self.assertEqual(flatten_value({"link": "https://x/y", "value": ""}), "")
        self.assertEqual(flatten_value({"display_value": "", "value": ""}), "")
        self.assertEqual(flatten_value({"display_value": None, "value": None}), "")

    def test_unrecognised_object_is_kept_as_compact_json(self):
        result = flatten_value({"b": 2, "a": 1})

        self.assertEqual(result, '{"a":1,"b":2}')
        self.assertEqual(json.loads(result), {"a": 1, "b": 2})

    def test_nested_object_inside_a_reference_is_not_lost(self):
        value = {"value": {"deep": "structure"}}

        self.assertEqual(json.loads(flatten_value(value)), value)

    def test_lists_become_json(self):
        self.assertEqual(flatten_value(["a", "b"]), '["a","b"]')

    def test_non_ascii_is_preserved_not_escaped(self):
        self.assertEqual(flatten_value({"a": "café"}), '{"a":"café"}')


class CollectFieldnamesTests(unittest.TestCase):
    def test_union_of_keys_in_first_seen_order(self):
        records = [
            {"number": "1", "state": "New"},
            {"number": "2", "priority": "1"},
            {"assigned_to": "x", "number": "3"},
        ]

        self.assertEqual(
            collect_fieldnames(records), ["number", "state", "priority", "assigned_to"]
        )

    def test_empty_input_has_no_columns(self):
        self.assertEqual(collect_fieldnames([]), [])


class WriteCsvTests(unittest.TestCase):
    def render(self, records, **kwargs) -> str:
        stream = io.StringIO()
        self.written = write_csv(records, stream, **kwargs)
        return stream.getvalue()

    def test_writes_header_and_rows(self):
        text = self.render([{"number": "INC1", "state": "New"}])

        self.assertEqual(parse_csv(text), [["number", "state"], ["INC1", "New"]])
        self.assertEqual(self.written, 1)

    def test_records_with_differing_keys_are_aligned(self):
        text = self.render(
            [
                {"number": "INC1", "state": "New"},
                {"number": "INC2", "priority": "1"},
            ]
        )

        self.assertEqual(
            parse_csv(text),
            [
                ["number", "state", "priority"],
                ["INC1", "New", ""],
                ["INC2", "", "1"],
            ],
        )

    def test_embedded_commas_quotes_and_newlines_round_trip(self):
        nasty = 'Disk "sda1" full, urgent\nSecond line'
        text = self.render([{"short_description": nasty}])

        self.assertEqual(parse_csv(text), [["short_description"], [nasty]])

    def test_reference_fields_are_flattened_into_single_cells(self):
        text = self.render(
            [{"number": "INC1", "assigned_to": REFERENCE_WITH_DISPLAY, "caller_id": REFERENCE}]
        )
        rows = parse_csv(text)

        self.assertEqual(rows[0], ["number", "assigned_to", "caller_id"])
        self.assertEqual(rows[1], ["INC1", "Beth Anglin", REFERENCE["value"]])

    def test_empty_record_set_writes_nothing(self):
        self.assertEqual(self.render([]), "")
        self.assertEqual(self.written, 0)

    def test_explicit_fieldnames_control_column_order_and_selection(self):
        text = self.render(
            [{"number": "INC1", "state": "New", "extra": "ignored"}],
            fieldnames=["state", "number"],
        )

        self.assertEqual(parse_csv(text), [["state", "number"], ["New", "INC1"]])

    def test_rows_end_with_a_single_newline(self):
        text = self.render([{"a": "1"}, {"a": "2"}])

        self.assertEqual(text, "a\n1\n2\n")


class WriteJsonTests(unittest.TestCase):
    def test_round_trips_records_including_nested_objects(self):
        records = [{"number": "INC1", "assigned_to": REFERENCE}]
        stream = io.StringIO()

        count = write_json(records, stream)

        self.assertEqual(count, 1)
        self.assertEqual(json.loads(stream.getvalue()), records)

    def test_output_ends_with_a_newline(self):
        stream = io.StringIO()
        write_json([], stream)

        self.assertEqual(stream.getvalue(), "[]\n")

    def test_non_ascii_is_written_literally(self):
        stream = io.StringIO()
        write_json([{"user": "José"}], stream)

        self.assertIn("José", stream.getvalue())


if __name__ == "__main__":
    unittest.main()
