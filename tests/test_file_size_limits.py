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


class DatasetSizeLimitTest(unittest.TestCase):
    def test_default_limit_matches_download_cap(self) -> None:
        from scalvs_metatron import geo_loader

        self.assertEqual(geo_loader.MAX_DATASET_BYTES, 64 * 1024 * 1024)
        self.assertEqual(geo_fetch._MAX_DATASET_BYTES, geo_loader.MAX_DATASET_BYTES)

    def test_oversized_dataset_is_refused(self) -> None:
        from scalvs_metatron import geo_loader
        from scalvs_metatron.geo_loader import GeoDataError, read_dataset_bytes

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "geoip.dat"
            target.write_bytes(b"x" * 33)
            with mock.patch.object(geo_loader, "MAX_DATASET_BYTES", 32):
                with self.assertRaisesRegex(GeoDataError, "larger than 32 bytes"):
                    read_dataset_bytes(target)

    def test_dataset_at_limit_is_read(self) -> None:
        from scalvs_metatron import geo_loader
        from scalvs_metatron.geo_loader import read_dataset_bytes

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "geoip.dat"
            target.write_bytes(b"x" * 32)
            with mock.patch.object(geo_loader, "MAX_DATASET_BYTES", 32):
                self.assertEqual(read_dataset_bytes(target), b"x" * 32)

    def test_from_files_refuses_oversized_dataset(self) -> None:
        from scalvs_metatron import geo_loader
        from scalvs_metatron.geo_loader import GeoDataError, GeoDataset

        with TemporaryDirectory() as tmp:
            geoip = Path(tmp) / "geoip.dat"
            geosite = Path(tmp) / "geosite.dat"
            geoip.write_bytes(b"x" * 64)
            geosite.write_bytes(b"")
            with mock.patch.object(geo_loader, "MAX_DATASET_BYTES", 32):
                with self.assertRaisesRegex(GeoDataError, "larger than"):
                    GeoDataset.from_files(geoip, geosite)

    def test_configured_load_refuses_oversized_dataset(self) -> None:
        import hashlib
        import os

        from scalvs_metatron import geo_hook, geo_loader
        from scalvs_metatron.geo_loader import GeoDataError

        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "geo"
            data.mkdir()
            payload = b"x" * 64
            for name in ("geoip.dat", "geosite.dat"):
                (data / name).write_bytes(payload)
            lockfile = Path(tmp) / "geo.lock.json"
            lockfile.write_text("{}", encoding="utf-8")
            lock = {
                "datasets": [
                    {"save_as": n, "sha256": hashlib.sha256(payload).hexdigest()}
                    for n in ("geoip.dat", "geosite.dat")
                ]
            }
            env = {"SCALVS_GEO_DATA_DIR": str(data), "SCALVS_GEO_LOCKFILE": str(lockfile)}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(geo_hook, "load_lock", return_value=lock),
                mock.patch.object(geo_loader, "MAX_DATASET_BYTES", 32),
            ):
                geo_hook.clear_geo_cache()
                with self.assertRaisesRegex(GeoDataError, "larger than 32 bytes"):
                    geo_hook.load_configured_dataset()
