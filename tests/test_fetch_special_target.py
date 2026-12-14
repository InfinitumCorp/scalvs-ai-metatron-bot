"""A fetch never renames a dataset over a FIFO or device."""

from __future__ import annotations

import os
import stat
import unittest

from scalvs_metatron.geo_fetch import GeoFetchError, fetch_datasets
from tests import test_fetch_stale_staging as staging


@unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFO support")
class SpecialTargetTests(unittest.TestCase):
    def setUp(self) -> None:
        # Same lockfile and empty destination as the staging tests.
        fixture = staging.StaleStagingTests("test_old_staging_files_are_removed")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.lock, self.out = fixture.lock, fixture.out
        self.transport = staging._Transport()

    def _refused(self) -> None:
        with self.assertRaises(GeoFetchError) as caught:
            fetch_datasets(self.lock, self.out, transport=self.transport)
        self.assertIn("not a regular file", str(caught.exception))

    def test_fifo_target_is_left_in_place(self) -> None:
        target = self.out / "geoip.dat"
        os.mkfifo(target)
        self._refused()
        self.assertTrue(stat.S_ISFIFO(target.lstat().st_mode))
        self.assertEqual([p.name for p in self.out.iterdir()], ["geoip.dat"])

    def test_symlink_to_a_fifo_is_left_in_place(self) -> None:
        pipe = self.out / "pipe"
        os.mkfifo(pipe)
        target = self.out / "geoip.dat"
        target.symlink_to(pipe)
        self._refused()
        self.assertTrue(target.is_symlink())
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["geoip.dat", "pipe"])


if __name__ == "__main__":
    unittest.main()
