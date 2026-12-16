"""A full disk behind stdout is an error, not a traceback. No network is used.

``/dev/full`` fails every write with ENOSPC, so these need Linux.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.test_fetch_closed_output import _CHILD, _write_lock

ROOT = Path(__file__).resolve().parents[1]
FULL = Path("/dev/full")


@unittest.skipUnless(FULL.is_char_device(), "needs /dev/full")
class UnwritableOutputTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def _run(self, *args: str, stdin: bytes = b"", stderr_full: bool = False):
        env = dict(os.environ)
        env.pop("PYTHONUNBUFFERED", None)
        env.pop("INFINITUM_GEO_ENABLED", None)
        env["SCALVS_METATRON_CONFIG"] = str(self.tmp / "settings.json")
        with FULL.open("wb") as full:
            return subprocess.run(
                [sys.executable, *args],
                cwd=ROOT,
                env=env,
                input=stdin,
                stdout=full,
                stderr=full if stderr_full else subprocess.PIPE,
                timeout=60,
            )

    def _assert_reported(self, result) -> None:
        errors = result.stderr.decode()
        self.assertEqual(result.returncode, 1, errors)
        self.assertEqual(len(errors.splitlines()), 1, errors)
        self.assertIn("error: output could not be written", errors)

    def test_commands_report_one_error(self) -> None:
        for command in (
            ["policy", "--ip", "1.1.1.1"],
            ["annotate", "--domain", "example.com"],
            ["settings"],
            ["settings", "--json"],
            ["status"],
            ["status", "--json"],
        ):
            with self.subTest(command=command):
                self._assert_reported(self._run("-m", "scalvs_metatron", *command))

    def test_batch_stops_with_one_error(self) -> None:
        result = self._run(
            "-m", "scalvs_metatron", "policy", "--input", "-", stdin=b"{}\n{}\n"
        )
        self._assert_reported(result)

    def test_exit_code_holds_when_stderr_is_full_too(self) -> None:
        result = self._run("-m", "scalvs_metatron", "settings", stderr_full=True)
        self.assertEqual(result.returncode, 1)

    def test_fetch_still_fetches_both_datasets(self) -> None:
        for entry_point in ("cli", "script"):
            for stderr_full in (False, True):
                with self.subTest(entry_point=entry_point, stderr_full=stderr_full):
                    lock = self.tmp / "geo.lock.json"
                    _write_lock(lock)
                    dest = self.tmp / f"geo-{entry_point}-{stderr_full}"
                    result = self._run(
                        "-c",
                        _CHILD,
                        entry_point,
                        str(lock),
                        str(dest),
                        stderr_full=stderr_full,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        sorted(path.name for path in dest.iterdir()),
                        ["geoip.dat", "geosite.dat"],
                    )
                    if not stderr_full:
                        errors = result.stderr.decode()
                        self.assertNotIn("Traceback", errors)
                        self.assertEqual(errors.count("warning: progress"), 1, errors)


if __name__ == "__main__":
    unittest.main()
