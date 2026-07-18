"""Runs the doctests embedded in the package documentation.

Keeps the examples in the docstrings honest: if a documented example stops
being true, `python3 -m unittest discover` fails.
"""

from __future__ import annotations

import doctest
import unittest

from servicenow_scraper import client, credentials, output, redact, retry, transport

MODULES = (client, credentials, output, redact, retry, transport)


def load_tests(loader, tests, ignore):  # noqa: ARG001 - unittest hook signature
    for module in MODULES:
        tests.addTests(doctest.DocTestSuite(module))
    return tests


if __name__ == "__main__":
    unittest.main()
