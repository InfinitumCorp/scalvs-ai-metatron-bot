"""dataset_status reports ok only for files the loader would accept."""

from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron import geo_hook, geo_loader
from scalvs_metatron.geo_fetch import GeoFetchError
from scalvs_metatron.geo_hook import dataset_status
from tests.dat_encode import sample_geoip, sample_geosite

_REPO_LOCK = Path(__file__).resolve().parent.parent / "data" / "geo.lock.json"


class DatasetStatusTest(unittest.TestCase):
    def setUp(self) -> None:
        names = ("SCALVS_GEO_DATA_DIR", "SCALVS_GEO_LOCKFILE", "SCALVS_METATRON_ROOT")
        self._saved = {name: os.environ.get(name) for name in names}
        self.addCleanup(self._restore)
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.data = root / "geo"
        self.data.mkdir()
        self.payloads = {"geoip.dat": sample_geoip(), "geosite.dat": sample_geosite()}
        entries = json.loads(_REPO_LOCK.read_text(encoding="utf-8"))["datasets"]
        for entry in entries:
            payload = self.payloads[entry["save_as"]]
            (self.data / entry["save_as"]).write_bytes(payload)
            entry["sha256"] = hashlib.sha256(payload).hexdigest()
        self.entries = entries
        self.lock = root / "geo.lock.json"
        self._write_lock()
        os.environ["SCALVS_GEO_DATA_DIR"] = str(self.data)
        os.environ["SCALVS_GEO_LOCKFILE"] = str(self.lock)

    def _restore(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _write_lock(self) -> None:
        self.lock.write_text(json.dumps({"datasets": self.entries}), encoding="utf-8")

    def _states(self) -> dict[str, str]:
        return {item["name"]: item["state"] for item in dataset_status()["datasets"]}

    def test_matching_files_are_ready(self) -> None:
        status = dataset_status()
        self.assertTrue(status["ready"])
        self.assertEqual(self._states(), {"geoip.dat": "ok", "geosite.dat": "ok"})
        self.assertEqual(status["data_dir"], str(self.data))
        self.assertEqual(status["lockfile"], str(self.lock))

    def test_uppercase_lock_digest_still_matches(self) -> None:
        self.entries[0]["sha256"] = self.entries[0]["sha256"].upper()
        self._write_lock()
        self.assertEqual(self._states()["geoip.dat"], "ok")

    def test_directory_in_place_of_dataset_is_not_reported_missing(self) -> None:
        (self.data / "geosite.dat").unlink()
        (self.data / "geosite.dat").mkdir()
        status = dataset_status()
        self.assertFalse(status["ready"])
        self.assertEqual(self._states()["geosite.dat"], "not a regular file")

    def test_absent_dataset_is_missing(self) -> None:
        (self.data / "geoip.dat").unlink()
        self.assertEqual(self._states()["geoip.dat"], "missing")

    def test_oversized_dataset_is_not_hashed(self) -> None:
        limit = len(self.payloads["geoip.dat"]) - 1
        with mock.patch.object(geo_loader, "MAX_DATASET_BYTES", limit), mock.patch.object(
            geo_hook, "sha256_file", wraps=geo_hook.sha256_file
        ) as hashed:
            states = self._states()
        self.assertEqual(states["geoip.dat"], "too large")
        hashed_paths = [call.args[0].name for call in hashed.call_args_list]
        self.assertNotIn("geoip.dat", hashed_paths)

    def test_file_at_size_limit_is_ok(self) -> None:
        limit = max(len(payload) for payload in self.payloads.values())
        with mock.patch.object(geo_loader, "MAX_DATASET_BYTES", limit):
            self.assertTrue(dataset_status()["ready"])

    def test_read_error_reports_unreadable(self) -> None:
        with mock.patch.object(geo_hook, "sha256_file", side_effect=PermissionError("denied")):
            status = dataset_status()
        self.assertFalse(status["ready"])
        self.assertEqual(
            {item["name"]: item["state"] for item in status["datasets"]},
            {"geoip.dat": "unreadable", "geosite.dat": "unreadable"},
        )

    def test_tampered_file_is_checksum_mismatch(self) -> None:
        (self.data / "geosite.dat").write_bytes(b"tampered")
        self.assertEqual(self._states()["geosite.dat"], "checksum mismatch")

    def test_missing_lockfile_raises(self) -> None:
        self.lock.unlink()
        with self.assertRaises(GeoFetchError):
            dataset_status()


if __name__ == "__main__":
    unittest.main()
