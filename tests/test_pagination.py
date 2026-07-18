"""Pagination: correct offsets, and termination in every shape of data set."""

from __future__ import annotations

import unittest

from servicenow_scraper.errors import ConfigError

from .support import FakeTransport, make_client, make_records, page


class PaginationTests(unittest.TestCase):
    def offsets_and_limits(self, transport: FakeTransport) -> list[tuple[str, str]]:
        return [
            (call.params["sysparm_offset"], call.params["sysparm_limit"])
            for call in transport.calls
        ]

    def test_single_short_page_needs_one_request(self):
        transport = FakeTransport(page(make_records(3)))
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=10)

        self.assertEqual(len(records), 3)
        self.assertEqual(transport.call_count, 1)

    def test_walks_pages_and_stops_on_the_final_short_page(self):
        transport = FakeTransport(
            page(make_records(2, start=0)),
            page(make_records(2, start=2)),
            page(make_records(1, start=4)),
        )
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=2)

        self.assertEqual(len(records), 5)
        self.assertEqual(
            [r["number"] for r in records],
            ["INC0000000", "INC0000001", "INC0000002", "INC0000003", "INC0000004"],
        )
        # The short third page ends the walk; no fourth request is made.
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(
            self.offsets_and_limits(transport), [("0", "2"), ("2", "2"), ("4", "2")]
        )

    def test_exact_multiple_of_page_size_stops_on_the_empty_page(self):
        # 4 records at page_size 2: the second page looks full, so the client
        # cannot know it is done until an empty third page comes back.
        transport = FakeTransport(
            page(make_records(2, start=0)),
            page(make_records(2, start=2)),
            page([]),
        )
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=2)

        self.assertEqual(len(records), 4)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(transport.calls[-1].params["sysparm_offset"], "4")

    def test_empty_first_page_yields_nothing_and_stops(self):
        transport = FakeTransport(page([]))
        client = make_client(transport)

        self.assertEqual(client.fetch_all("incident", page_size=50), [])
        self.assertEqual(transport.call_count, 1)

    def test_limit_smaller_than_page_size_shrinks_the_request(self):
        transport = FakeTransport(page(make_records(3)))
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=100, limit=3)

        self.assertEqual(len(records), 3)
        self.assertEqual(transport.calls[0].params["sysparm_limit"], "3")

    def test_limit_spanning_pages_shrinks_only_the_final_request(self):
        transport = FakeTransport(
            page(make_records(2, start=0)),
            page(make_records(1, start=2)),
        )
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=2, limit=3)

        self.assertEqual(len(records), 3)
        self.assertEqual(
            self.offsets_and_limits(transport), [("0", "2"), ("2", "1")]
        )

    def test_limit_reached_exactly_makes_no_further_request(self):
        transport = FakeTransport(
            page(make_records(2, start=0)),
            page(make_records(2, start=2)),
        )
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=2, limit=4)

        self.assertEqual(len(records), 4)
        # A third request would be wasted work: the limit is already satisfied.
        self.assertEqual(transport.call_count, 2)

    def test_limit_larger_than_the_data_set_still_terminates(self):
        transport = FakeTransport(page(make_records(2)), page([]))
        client = make_client(transport)

        self.assertEqual(len(client.fetch_all("incident", page_size=2, limit=1000)), 2)
        self.assertEqual(transport.call_count, 2)

    def test_zero_limit_fetches_nothing(self):
        transport = FakeTransport()
        client = make_client(transport)

        self.assertEqual(client.fetch_all("incident", limit=0), [])
        self.assertEqual(transport.call_count, 0)

    def test_iteration_is_lazy(self):
        transport = FakeTransport(
            page(make_records(2, start=0)),
            page(make_records(2, start=2)),
            page([]),
        )
        client = make_client(transport)

        iterator = client.iter_records("incident", page_size=2)
        first = next(iterator)

        self.assertEqual(first["number"], "INC0000000")
        # Only the page containing the first record has been fetched.
        self.assertEqual(transport.call_count, 1)

    def test_over_large_page_is_truncated_to_the_requested_size(self):
        # An instance that ignores sysparm_limit must not corrupt our offsets.
        transport = FakeTransport(
            page(make_records(5, start=0)),
            page(make_records(1, start=2)),
        )
        client = make_client(transport)

        records = client.fetch_all("incident", page_size=2)

        self.assertEqual(len(records), 3)
        self.assertEqual(self.offsets_and_limits(transport), [("0", "2"), ("2", "2")])

    def test_query_and_fields_are_sent_on_every_page(self):
        transport = FakeTransport(
            page(make_records(1, start=0)),
            page(make_records(1, start=1)),
            page([]),
        )
        client = make_client(transport)

        client.fetch_all(
            "incident",
            query="active=true",
            fields=["number", "state"],
            display_value="all",
            page_size=1,
        )

        for call in transport.calls:
            self.assertEqual(call.params["sysparm_query"], "active=true")
            self.assertEqual(call.params["sysparm_fields"], "number,state")
            self.assertEqual(call.params["sysparm_display_value"], "all")
            self.assertEqual(call.path, "/api/now/table/incident")

    def test_single_record_object_is_wrapped_in_a_list(self):
        # Fetching one record by sys_id returns a bare object rather than an
        # array; normalise it so callers always see a list.
        from .support import json_response

        transport = FakeTransport(json_response({"result": {"number": "INC1"}}))
        client = make_client(transport)

        self.assertEqual(client.fetch_page("incident", limit=1), [{"number": "INC1"}])

    def test_invalid_paging_arguments_are_rejected(self):
        client = make_client(FakeTransport())

        with self.assertRaises(ConfigError):
            client.fetch_all("incident", page_size=0)
        with self.assertRaises(ConfigError):
            client.fetch_all("incident", limit=-1)


if __name__ == "__main__":
    unittest.main()
