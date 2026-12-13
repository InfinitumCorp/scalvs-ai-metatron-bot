"""`status --lock/--dest` check a custom fetch; a closed stdin is a clean error."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests import test_cli
from tests.test_cli import run


# Import the module, not the class, so the loader does not collect CliTest here.
class StatusPathsTest(test_cli.CliTest):
    def _status(self, *extra: str) -> tuple[int, dict | None, str]:
        code, out, err = run(["status", "--config", self.config, "--json", *extra])
        return code, json.loads(out) if out else None, err

    def test_lock_and_dest_win_over_environment(self) -> None:
        data = self._install_sample_datasets()
        lock = Path(os.environ["SCALVS_GEO_LOCKFILE"])
        other = data.parent / "other"
        shutil.copytree(data, other)
        other_lock = data.parent / "other.lock.json"
        shutil.copyfile(lock, other_lock)
        os.environ["SCALVS_GEO_DATA_DIR"] = str(data.parent / "nowhere")
        os.environ["SCALVS_GEO_LOCKFILE"] = str(data.parent / "nowhere.json")

        code, payload, err = self._status(
            "--lock", str(other_lock), "--dest", str(other)
        )

        self.assertEqual(code, 0, err)
        self.assertEqual(payload["data_dir"], str(other))
        self.assertEqual(payload["lockfile"], str(other_lock))
        self.assertIs(payload["ready"], True)

    def test_dest_without_datasets_is_not_ready(self) -> None:
        data = self._install_sample_datasets()
        code, payload, err = self._status("--dest", str(data.parent / "empty"))
        self.assertEqual(code, 1, err)
        self.assertEqual(
            [item["state"] for item in payload["datasets"]], ["missing", "missing"]
        )

    def test_missing_explicit_lockfile_is_a_one_line_error(self) -> None:
        data = self._install_sample_datasets()
        code, payload, err = self._status("--lock", str(data.parent / "no.json"))
        self.assertEqual(code, 1)
        self.assertIsNone(payload)
        self.assertEqual(err.count("\n"), 1, err)
        self.assertTrue(err.startswith("error: "), err)


# Keep only the tests defined here; the inherited ones run in test_cli.
for _name in [n for n in dir(test_cli.CliTest) if n.startswith("test_")]:
    if _name not in StatusPathsTest.__dict__:
        setattr(StatusPathsTest, _name, None)
del _name


@unittest.skipUnless(os.name == "posix", "closes fd 0 before exec")
class ClosedStdinTest(unittest.TestCase):
    def test_input_dash_with_closed_stdin(self) -> None:
        for command in ("annotate", "policy"):
            with self.subTest(command=command):
                result = subprocess.run(
                    [sys.executable, "-m", "scalvs_metatron", command,
                     "--no-geo-routing", "--input", "-"],
                    cwd=Path(__file__).resolve().parent.parent,
                    preexec_fn=lambda: os.close(0),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "error: --input -: stdin is closed\n")


if __name__ == "__main__":
    unittest.main()
