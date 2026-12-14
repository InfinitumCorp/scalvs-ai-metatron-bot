"""A downloaded dataset reaches the disk before it takes the dataset's name."""

from __future__ import annotations

import errno
import os
import unittest
from unittest import mock

from scalvs_metatron.geo_fetch import GeoFetchError, fetch_datasets
from tests import test_fetch_stale_staging as staging


class DownloadDurabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        # Same lockfile and empty destination as the staging tests.
        fixture = staging.StaleStagingTests("test_old_staging_files_are_removed")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.lock, self.out = fixture.lock, fixture.out

    def _fetch(self) -> None:
        fetch_datasets(self.lock, self.out, transport=staging._Transport())

    def test_each_download_is_synced_before_it_is_renamed(self) -> None:
        synced: list[list[str]] = []
        real_fsync = os.fsync

        def record(descriptor: int) -> None:
            info = os.fstat(descriptor)
            synced.append(
                [p.name for p in self.out.iterdir() if os.path.samestat(p.stat(), info)]
            )
            real_fsync(descriptor)

        with mock.patch("os.fsync", record):
            self._fetch()
        self.assertEqual(len(synced), 2)
        for names, dataset in zip(synced, ("geoip.dat", "geosite.dat")):
            self.assertEqual(len(names), 1)
            self.assertTrue(names[0].startswith(f".{dataset}."), names)
            self.assertTrue(names[0].endswith(".partial"), names)

    def test_failed_sync_keeps_the_old_dataset_and_no_staging_file(self) -> None:
        target = self.out / "geoip.dat"
        target.write_bytes(b"old dataset")
        failure = OSError(errno.EIO, "I/O error")
        with mock.patch("os.fsync", side_effect=failure):
            with self.assertRaises(GeoFetchError) as caught:
                self._fetch()
        self.assertIn("cannot be saved to disk", str(caught.exception))
        self.assertEqual(target.read_bytes(), b"old dataset")
        self.assertEqual([p.name for p in self.out.iterdir()], ["geoip.dat"])


if __name__ == "__main__":
    unittest.main()
