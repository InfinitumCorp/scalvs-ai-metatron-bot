"""`annotate` and `policy` accept the same --lock/--dest as `fetch`."""

from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from tests import test_cli
from tests.test_cli import run


# Import the module, not the class, so the loader does not collect CliTest here.
class LookupPathsTest(test_cli.CliTest):
    def _custom_location(self) -> tuple[str, str]:
        """Sample data that only --lock and --dest point at."""
        data = self._install_sample_datasets()
        other = data.parent / "other dir"
        shutil.move(data, other)
        lock = data.parent / "other.lock.json"
        shutil.move(os.environ["SCALVS_GEO_LOCKFILE"], lock)
        os.environ["SCALVS_GEO_DATA_DIR"] = str(data.parent / "nowhere")
        os.environ["SCALVS_GEO_LOCKFILE"] = str(data.parent / "nowhere.json")
        return str(lock), str(other)

    def _lookup(self, command: str, *extra: str) -> tuple[int, str, str]:
        return run([command, "--config", self.config, *extra])

    def test_single_record_reads_the_given_location(self) -> None:
        lock, data = self._custom_location()
        for command in ("annotate", "policy"):
            with self.subTest(command=command):
                code, out, err = self._lookup(
                    command, "--geo-routing", "--lock", lock, "--dest", data,
                    "--ip", "192.0.2.1",
                )
                self.assertEqual(code, 0, err)
                self.assertIn("countries", json.loads(out)["geo"])

    def test_batch_reads_the_given_location(self) -> None:
        lock, data = self._custom_location()
        records = Path(self.tmp.name) / "records.jsonl"
        records.write_text('{"ip":"192.0.2.1"}\n', encoding="utf-8")
        for command in ("annotate", "policy"):
            with self.subTest(command=command):
                code, out, err = self._lookup(
                    command, "--geo-routing", "--lock", lock, "--dest", data,
                    "--input", str(records),
                )
                self.assertEqual(code, 0, err)
                self.assertIn("countries", json.loads(out)["geo"])

    def test_checksum_is_still_enforced(self) -> None:
        lock, data = self._custom_location()
        with open(Path(data) / "geoip.dat", "ab") as stream:
            stream.write(b"\x00")
        code, out, err = self._lookup(
            "policy", "--geo-routing", "--lock", lock, "--dest", data,
            "--ip", "192.0.2.1",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("checksum mismatch", err)

    def test_missing_dataset_hint_names_the_same_location(self) -> None:
        lock, data = self._custom_location()
        os.remove(Path(data) / "geoip.dat")
        code, out, err = self._lookup(
            "policy", "--geo-routing", "--lock", lock, "--dest", data,
            "--ip", "192.0.2.1",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.count("\n"), 1, err)
        self.assertIn("fetch --lock ", err)
        # The directory name has a space, so it must be quoted.
        self.assertIn(f"--dest '{data}'" if os.name == "posix" else "--dest ", err)

    def test_routing_off_ignores_both_paths(self) -> None:
        missing = str(Path(self.tmp.name) / "absent")
        code, out, err = self._lookup(
            "policy", "--lock", missing, "--dest", missing, "--ip", "192.0.2.1"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"route": "default"})


# Keep only the tests defined here; the inherited ones run in test_cli.
for _name in [n for n in dir(test_cli.CliTest) if n.startswith("test_")]:
    if _name not in LookupPathsTest.__dict__:
        setattr(LookupPathsTest, _name, None)
del _name


if __name__ == "__main__":
    unittest.main()
