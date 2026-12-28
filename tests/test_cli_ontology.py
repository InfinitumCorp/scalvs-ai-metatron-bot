"""The `ontology` CLI subcommand: JSON Lines in, JSON Lines out."""

from __future__ import annotations

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import mock

from scalvs_metatron import cli

ADMIN = {"id": "root", "roles": ["admin"]}


def run(lines: list[str], *extra: str) -> tuple[int, list, str]:
    data = ("\n".join(lines) + "\n").encode()
    out, err = StringIO(), StringIO()
    stdin = mock.Mock(buffer=BytesIO(data))
    with mock.patch("sys.stdin", stdin), redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["ontology", *extra])
    return code, [json.loads(x) for x in out.getvalue().splitlines()], err.getvalue()


class OntologyCliTest(unittest.TestCase):
    def test_tools_listing(self) -> None:
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["ontology", "--tools"]), 0)
        names = {t["name"] for t in json.loads(out.getvalue())["tools"]}
        self.assertTrue({"ontology.tag_intent", "ontology.escalate_to_human", "ontology.close_session"} <= names)

    def test_route_request(self) -> None:
        code, out, _ = run([json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"})])
        self.assertEqual(code, 0)
        self.assertEqual(out[0]["status"], 200)

    def test_bad_lines_reported_rest_run(self) -> None:
        good = json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"})
        code, out, err = run(["not json", '{"principal": {"id": "x"}}', "[1]", '{"a": NaN}', good])
        self.assertEqual(code, 1)
        self.assertEqual(len(out), 1)
        self.assertIn("line 1", err)
        self.assertIn("line 4", err)

    def test_invalid_principal_shapes_rejected(self) -> None:
        bad = [
            {"method": "GET", "path": "/ontology/schema"},
            {"principal": {"id": "a", "roles": "admin"}, "method": "GET", "path": "/x"},
            {"principal": {"id": "a", "attributes": []}, "method": "GET", "path": "/x"},
            {"principal": ADMIN},
        ]
        code, out, err = run([json.dumps(b) for b in bad])
        self.assertEqual(code, 1)
        self.assertEqual(out, [])
        self.assertEqual(err.count("error: line"), 4)

    def test_non_string_principal_id_and_role_items_rejected(self) -> None:
        bad = [
            {"principal": {"id": 5}, "method": "GET", "path": "/ontology/schema"},
            {"principal": {"id": "a", "roles": ["ok", 3]}, "method": "GET", "path": "/ontology/schema"},
        ]
        code, out, err = run([json.dumps(b) for b in bad])
        self.assertEqual(code, 1)
        self.assertEqual(out, [])
        self.assertEqual(err.count("error: line"), 2)

    def test_unknown_tool_is_error_status_not_crash(self) -> None:
        code, out, _ = run([json.dumps({"principal": ADMIN, "tool": "nope", "arguments": {}})])
        self.assertEqual(code, 0)
        self.assertGreaterEqual(out[0]["status"], 400)

    def test_file_backed_audit_route(self) -> None:
        with TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.jsonl"
            code, out, _ = run(
                [json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/audit"})],
                "--audit", str(audit),
            )
            self.assertEqual(code, 0)
            self.assertEqual(out[0]["status"], 200)

    def test_action_on_missing_object_is_client_error(self) -> None:
        req = {"principal": ADMIN, "tool": "ontology.close_session",
               "arguments": {"object_id": "nope", "resolved": True}}
        code, out, _ = run([json.dumps(req)])
        self.assertEqual(code, 0)
        self.assertTrue(400 <= out[0]["status"] < 500)

    def test_non_object_and_blank_lines(self) -> None:
        good = json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"})
        code, out, err = run(["[1,2]", "", good])
        self.assertEqual(code, 1)
        self.assertEqual(len(out), 1)
        self.assertIn("line 1", err)

    def test_audit_file_persists_across_runs(self) -> None:
        with TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.jsonl"
            req = json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/audit"})
            first = run([req], "--audit", str(audit))
            second = run([req], "--audit", str(audit))
            self.assertEqual((first[0], second[0]), (0, 0))
            self.assertEqual(first[1][0]["status"], 200)
            self.assertEqual(second[1][0]["status"], 200)


class OntologyCliPersistenceTest(unittest.TestCase):
    def test_store_and_lineage_files_round_trip_across_runs(self) -> None:
        with TemporaryDirectory() as tmp:
            store = Path(tmp) / "onto.json"
            lineage = Path(tmp) / "lineage.json"
            req = json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"})
            first = run([req], "--store", str(store), "--lineage", str(lineage))
            second = run([req], "--store", str(store), "--lineage", str(lineage))
            self.assertEqual((first[0], second[0]), (0, 0))
            self.assertEqual(first[1][0]["status"], 200)
            self.assertEqual(first[1][0]["body"], second[1][0]["body"])
            self.assertTrue(store.exists())


if __name__ == "__main__":
    unittest.main()


class OntologyCliInputFileTest(unittest.TestCase):
    def test_tool_call_line_and_missing_route_keys(self) -> None:
        code, out, err = run([
            json.dumps({"principal": ADMIN, "tool": "ontology.nope", "arguments": {}}),
            json.dumps({"principal": ADMIN}),
        ])
        self.assertEqual(code, 1)
        self.assertEqual(len(out), 1)
        self.assertGreaterEqual(out[0]["status"], 400)
        self.assertIn("tool or method+path", err)

    def test_missing_input_file_is_clean_error(self) -> None:
        out, err = StringIO(), StringIO()
        with TemporaryDirectory() as d, redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["ontology", "--input", str(Path(d) / "nope.jsonl")])
        self.assertNotEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("error", err.getvalue())


class OntologyCliInputFileSuccessTest(unittest.TestCase):
    def test_input_file_serves_requests(self) -> None:
        out, err = StringIO(), StringIO()
        with TemporaryDirectory() as d:
            src = Path(d) / "in.jsonl"
            src.write_text(json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"}) + "\n")
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["ontology", "--input", str(src)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue().splitlines()[0])["status"], 200)
        self.assertEqual(err.getvalue(), "")


class OntologyCliPrecedenceTest(unittest.TestCase):
    def test_principal_without_roles_is_accepted_and_tool_wins_over_route(self) -> None:
        line = json.dumps({"principal": {"id": "anon"}, "method": "GET", "path": "/ontology/schema", "tool": "nope.unknown"})
        code, out, err = run([line])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertGreaterEqual(out[0]["status"], 400)
