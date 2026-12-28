"""Ontology CLI: malformed request lines are reported, later lines still run."""

from __future__ import annotations

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from unittest import mock

from scalvs_metatron import cli

ADMIN = {"id": "root", "roles": ["admin"]}


def run_bytes(data: bytes) -> tuple[int, list, str]:
    out, err = StringIO(), StringIO()
    with mock.patch("sys.stdin", mock.Mock(buffer=BytesIO(data))), redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["ontology"])
    return code, [json.loads(x) for x in out.getvalue().splitlines()], err.getvalue()


class OntologyCliBadInputTest(unittest.TestCase):
    good = json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"}).encode()

    def test_nan_constant_rejected_then_next_line_served(self) -> None:
        bad = b'{"principal": {"id": "x"}, "tool": "t", "arguments": {"n": NaN}}'
        code, out, err = run_bytes(bad + b"\n" + self.good + b"\n")
        self.assertEqual(code, 1)
        self.assertIn("line 1", err)
        self.assertIn("NaN", err)
        self.assertEqual([o["status"] for o in out], [200])

    def test_invalid_utf8_rejected_then_next_line_served(self) -> None:
        code, out, err = run_bytes(b"\xff\xfe\n" + self.good + b"\n")
        self.assertEqual(code, 1)
        self.assertIn("line 1", err)
        self.assertEqual([o["status"] for o in out], [200])


if __name__ == "__main__":
    unittest.main()


class OntologyCliMalformedJsonTest(unittest.TestCase):
    good = OntologyCliBadInputTest.good

    def test_truncated_json_rejected_then_next_line_served(self) -> None:
        code, out, err = run_bytes(b'{"principal": {"id": "x"\n' + self.good + b"\n")
        self.assertEqual(code, 1)
        self.assertIn("line 1", err)
        self.assertEqual([o["status"] for o in out], [200])

    def test_non_string_tool_name_does_not_crash(self) -> None:
        bad = json.dumps({"principal": ADMIN, "tool": 7}).encode()
        code, out, err = run_bytes(bad + b"\n" + self.good + b"\n")
        self.assertEqual(out[-1]["status"], 200)
        self.assertEqual(len(out) + err.count("line 1"), 2)
