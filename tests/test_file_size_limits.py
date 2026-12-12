"""Oversized settings and lockfiles are refused before they are parsed."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron import geo_fetch, settings
from scalvs_metatron.geo_fetch import GeoFetchError, load_lock
from scalvs_metatron.settings import SettingsError, read_settings


class SettingsSizeLimitTest(unittest.TestCase):
    def test_oversized_settings_file_is_refused(self) -> None:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings.json"
            target.write_bytes(b'{"geo_routing": true}' + b" " * 64)
            with mock.patch.object(settings, "_MAX_SETTINGS_BYTES", 32):
                with self.assertRaisesRegex(SettingsError, "larger than 32 bytes"):
                    read_settings(target)

    def test_settings_file_at_limit_is_read(self) -> None:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings.json"
            payload = b'{"geo_routing": true}'
            target.write_bytes(payload)
            with mock.patch.object(settings, "_MAX_SETTINGS_BYTES", len(payload)):
                self.assertEqual(read_settings(target), {"geo_routing": True})

    def test_default_limit_is_one_mebibyte(self) -> None:
        self.assertEqual(settings._MAX_SETTINGS_BYTES, 1024 * 1024)

    def test_bom_still_accepted(self) -> None:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "settings.json"
            target.write_bytes(b"\xef\xbb\xbf" + json.dumps({"a": 1}).encode())
            self.assertEqual(read_settings(target), {"a": 1})


class LockfileSizeLimitTest(unittest.TestCase):
    def test_oversized_lockfile_is_refused(self) -> None:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "geo.lock.json"
            target.write_bytes(b'{"datasets": []}' + b" " * 64)
            with mock.patch.object(geo_fetch, "_MAX_LOCK_BYTES", 32):
                with self.assertRaisesRegex(GeoFetchError, "larger than 32 bytes"):
                    load_lock(target)

    def test_small_lockfile_reaches_validation(self) -> None:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "geo.lock.json"
            target.write_bytes(b'{"datasets": []}')
            with self.assertRaisesRegex(GeoFetchError, "does not list any datasets"):
                load_lock(target)

    def test_shipped_lockfile_fits_under_limit(self) -> None:
        shipped = Path(geo_fetch.__file__).with_name("geo.lock.json")
        self.assertLess(shipped.stat().st_size, geo_fetch._MAX_LOCK_BYTES)
        self.assertEqual(len(load_lock(shipped)["datasets"]), 2)


if __name__ == "__main__":
    unittest.main()
