"""With stderr closed, error text never lands among the results on stdout."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "fetch_geo_data.py"


@unittest.skipUnless(os.name == "posix", "closes file descriptor 2 in the child")
class ClosedStderrTests(unittest.TestCase):
    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        # Nothing here exists, so no command can download or read a dataset.
        self.missing = str(self.work / "absent.json")

    def run_closed(self, *command: str, text: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, *command],
            cwd=self.work,
            env={
                **os.environ,
                "PYTHONPATH": str(ROOT),
                "INFINITUM_GEO_ENABLED": "off",
                "SCALVS_METATRON_CONFIG": str(self.work / "settings.json"),
            },
            input=text,
            stdout=subprocess.PIPE,
            preexec_fn=lambda: os.close(2),
            text=True,
            timeout=60,
        )

    def test_bad_batch_line_does_not_join_the_results(self) -> None:
        result = self.run_closed(
            "-m", "scalvs_metatron", "annotate", "--input", "-",
            text='not json\n{"ip":"192.0.2.1"}\n',
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '{"ip":"192.0.2.1"}\n')

    def test_errors_leave_stdout_empty(self) -> None:
        cases = {
            "usage": (("-m", "scalvs_metatron", "policy", "--domain", ""), 2),
            "status": (
                ("-m", "scalvs_metatron", "status", "--json", "--lock", self.missing),
                1,
            ),
            "fetch script": ((str(SCRIPT), "--lock", self.missing), 1),
            "fetch script usage": ((str(SCRIPT), "--lock", ""), 2),
        }
        for name, (command, code) in cases.items():
            with self.subTest(command=name):
                result = self.run_closed(*command)
                self.assertEqual(result.returncode, code)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
