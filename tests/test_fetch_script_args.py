"""scripts/fetch_geo_data.py treats its arguments as `fetch` does."""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from scalvs_metatron import geo_fetch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "fetch_geo_data.py"


class FetchScriptArgumentTests(unittest.TestCase):
    def test_empty_path_is_a_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            # The other path cannot work either, so nothing is ever downloaded.
            missing = str(Path(work) / "absent.json")
            cases = {
                "--dest": ["--lock", missing, "--dest", ""],
                "--lock": ["--lock", "", "--dest", work],
            }
            for option, arguments in cases.items():
                with self.subTest(option=option):
                    result = subprocess.run(
                        [sys.executable, str(SCRIPT), *arguments],
                        cwd=work,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(f"{option}: path must not be empty", result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(list(Path(work).iterdir()), [])

    def test_interrupt_exits_130_without_a_traceback(self) -> None:
        class Interrupted:
            def read_text(self, url: str) -> str:
                raise KeyboardInterrupt

        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as work, redirect_stderr(stderr):
            code = geo_fetch.main(
                ["--lock", str(ROOT / "data" / "geo.lock.json"), "--dest", work],
                transport=Interrupted(),
            )
        self.assertEqual(code, 130)
        self.assertEqual(stderr.getvalue(), "interrupted\n")


if __name__ == "__main__":
    unittest.main()
