"""Batch input is read with a bounded line length."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scalvs_metatron import cli

_LIMIT = 64


def _record(size: int) -> bytes:
    """A valid JSON record of exactly ``size`` bytes."""
    empty = b'{"note":""}'
    return b'{"note":"' + b"a" * (size - len(empty)) + b'"}'


@mock.patch.object(cli, "_MAX_LINE_BYTES", _LIMIT)
class BatchLineLimitTests(unittest.TestCase):
    def _run(self, payload: bytes) -> tuple[int, list[dict], str]:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "records.jsonl"
            source.write_bytes(payload)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(
                    ["annotate", "--input", str(source), "--no-geo-routing"]
                )
        results = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, results, err.getvalue()

    def test_line_at_the_limit_is_accepted(self) -> None:
        for ending in (b"\n", b""):
            code, results, err = self._run(_record(_LIMIT) + ending)
            self.assertEqual((code, len(results), err), (0, 1, ""))

    def test_line_over_the_limit_is_rejected(self) -> None:
        for ending in (b"\n", b""):
            code, results, err = self._run(_record(_LIMIT + 1) + ending)
            self.assertEqual((code, results), (1, []))
            self.assertEqual(err, f"error: line 1: line is longer than {_LIMIT} bytes\n")

    def test_later_lines_keep_their_numbers(self) -> None:
        payload = b"\n".join(
            [b'{"n":1}', _record(_LIMIT * 5), b'{"n":3}', b"not json"]
        )
        code, results, err = self._run(payload)
        self.assertEqual(code, 1)
        self.assertEqual(results, [{"n": 1}, {"n": 3}])
        lines = err.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("error: line 2: line is longer"))
        self.assertTrue(lines[1].startswith("error: line 4: "))

    def test_oversized_line_is_never_read_whole(self) -> None:
        sizes = []

        class Recording(io.BytesIO):
            def readline(self, size=-1):
                line = super().readline(size)
                sizes.append(len(line))
                return line

        stream = Recording(b"a" * (_LIMIT * 10) + b"\n{}\n")
        self.assertEqual(list(cli._bounded_lines(stream)), [None, b"{}\n"])
        self.assertLessEqual(max(sizes), _LIMIT + 1)


if __name__ == "__main__":
    unittest.main()
