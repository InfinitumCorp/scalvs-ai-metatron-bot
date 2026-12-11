"""Batch mode as a long-running pipe, and the values it accepts."""

from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron import cli
from scalvs_metatron.geo_hook import annotate, policy_decision
from scalvs_metatron.geo_loader import GeoDataError, GeoDataset

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def fixture_dataset() -> GeoDataset:
    return GeoDataset.from_files(FIXTURES / "geoip.dat", FIXTURES / "geosite.dat")


class DeepRecordTest(unittest.TestCase):
    def test_record_too_deep_to_write_does_not_stop_the_batch(self) -> None:
        # Depths around 10000 parse but cannot be serialized on CPython 3.14.
        deep = "".join(
            '{"a":' * depth + "1" + "}" * depth + "\n" for depth in (10_000, 200_000)
        )
        result = subprocess.run(
            [
                sys.executable, "-m", "scalvs_metatron", "annotate",
                "--no-geo-routing", "--input", "-",
            ],
            input=(deep + '{"ok":1}\n').encode(),
            capture_output=True,
            env=dict(os.environ, PYTHONPATH=str(ROOT)),
            timeout=60,
        )
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertIn(b"error: line 2:", result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], b'{"ok":1}')


class PipeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _start(self) -> subprocess.Popen:
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        env.pop("PYTHONUNBUFFERED", None)
        process = subprocess.Popen(
            [
                sys.executable, "-m", "scalvs_metatron", "policy",
                "--no-geo-routing", "--input", "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.tmp.name,
            env=env,
        )

        def cleanup() -> None:
            process.kill()
            process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass

        self.addCleanup(cleanup)
        return process

    def test_each_result_arrives_before_stdin_closes(self) -> None:
        process = self._start()
        for _ in range(2):
            process.stdin.write(b"{}\n")
            process.stdin.flush()
            received: list[bytes] = []
            reader = threading.Thread(
                target=lambda: received.append(process.stdout.readline()), daemon=True
            )
            reader.start()
            reader.join(30)
            self.assertTrue(received, "no result while stdin was still open")
            self.assertEqual(json.loads(received[0]), {"route": "default"})

    def test_closed_output_pipe_exits_quietly(self) -> None:
        process = self._start()
        process.stdout.close()
        try:
            process.stdin.write(b"{}\n" * 5)
            process.stdin.close()
        except OSError:
            pass  # the child may already have exited
        stderr = process.stderr.read()
        self.assertEqual(process.wait(30), 1)
        self.assertEqual(stderr, b"")


class BatchValueTest(unittest.TestCase):
    def _batch(self, payload: bytes) -> tuple[int, list[dict], str]:
        stdout, stderr = StringIO(), StringIO()
        stdin = mock.Mock(buffer=BytesIO(payload))
        with (
            mock.patch.object(cli, "load_configured_dataset", fixture_dataset),
            mock.patch.object(sys, "stdin", stdin),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli.main(["annotate", "--geo-routing", "--input", "-"])
        results = [json.loads(line) for line in stdout.getvalue().splitlines()]
        return code, results, stderr.getvalue()

    def test_non_string_subjects_are_reported_per_line(self) -> None:
        code, results, err = self._batch(
            b'{"domain":["example.com"]}\n{"ip":16909060}\n{"id":1,"ip":null}\n'
        )
        self.assertEqual(code, 1)
        self.assertEqual([item["id"] for item in results], [1])
        self.assertIn("line 1: domain must be a string", err)
        self.assertIn("line 2: ip must be a string", err)

    def test_non_finite_numbers_are_rejected(self) -> None:
        code, results, err = self._batch(
            b'{"score":NaN}\n{"score":-Infinity}\n{"score":1e999}\n{"score":1.5}\n'
        )
        self.assertEqual(code, 1)
        self.assertEqual([item["score"] for item in results], [1.5])
        for number in (1, 2, 3):
            self.assertIn(f"line {number}:", err)

    def test_library_accepts_address_objects_and_rejects_other_types(self) -> None:
        dataset = fixture_dataset()
        address = ipaddress.ip_address("192.0.2.1")
        annotate({"ip": address}, flag=True, dataset=dataset)
        with self.assertRaises(GeoDataError):
            policy_decision({"domain": 5}, flag=True, dataset=dataset)

    def test_interrupt_exits_130_without_a_traceback(self) -> None:
        stderr = StringIO()
        with (
            mock.patch.object(cli, "fetch_datasets", side_effect=KeyboardInterrupt),
            redirect_stderr(stderr),
        ):
            self.assertEqual(cli.main(["fetch"]), 130)
        self.assertEqual(stderr.getvalue(), "interrupted\n")


if __name__ == "__main__":
    unittest.main()
