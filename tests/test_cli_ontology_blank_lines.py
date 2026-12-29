"""Blank input lines are skipped by the ontology CLI without counting as failures."""

from __future__ import annotations

import json
import unittest

from tests.test_cli_ontology import ADMIN, run


class OntologyCliBlankLinesTest(unittest.TestCase):
    def test_blank_lines_skipped(self) -> None:
        req = json.dumps({"principal": ADMIN, "method": "GET", "path": "/schema"})
        code, out, err = run(["", req, "   ", req])
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 2)
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
