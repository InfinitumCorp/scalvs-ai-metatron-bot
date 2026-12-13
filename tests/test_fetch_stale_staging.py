"""A later fetch removes staging files left by a killed one, and nothing else."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from scalvs_metatron.geo_fetch import fetch_datasets

_HEX = "0123456789abcdef" * 2
_PAYLOADS = {"geoip.dat": b"geoip-bytes", "dlc.dat": b"site-bytes"}


def _lock() -> dict:
    datasets = []
    for repo, asset, save_as in (
        ("geoip", "geoip.dat", "geoip.dat"),
        ("domain-list-community", "dlc.dat", "geosite.dat"),
    ):
        url = f"https://github.com/v2fly/{repo}/releases/download/v1/{asset}"
        datasets.append(
            {
                "name": save_as,
                "source": f"v2fly/{repo}",
                "tag": "v1",
                "asset": asset,
                "url": url,
                "sha256_url": url + ".sha256sum",
                "sha256": hashlib.sha256(_PAYLOADS[asset]).hexdigest(),
                "license": "test",
                "save_as": save_as,
            }
        )
    return {"datasets": datasets}


class _Transport:
    def read_text(self, url: str) -> str:
        asset = url.rsplit("/", 1)[1].removesuffix(".sha256sum")
        return f"{hashlib.sha256(_PAYLOADS[asset]).hexdigest()}  {asset}\n"

    def download(self, url: str, dest: Path) -> None:
        dest.write_bytes(_PAYLOADS[url.rsplit("/", 1)[1]])


class StaleStagingTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.lock = root / "geo.lock.json"
        self.lock.write_text(json.dumps(_lock()), encoding="utf-8")
        self.out = root / "out"
        self.out.mkdir()

    def _file(self, name: str, age_seconds: float) -> Path:
        path = self.out / name
        path.write_bytes(b"x")
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
        return path

    def _fetch(self) -> None:
        fetch_datasets(self.lock, self.out, transport=_Transport())

    def test_old_staging_files_are_removed(self) -> None:
        stale = [
            self._file(f".geoip.dat.123.{_HEX}.partial", 2 * 86400),
            self._file(f".geosite.dat.4567.{_HEX}.partial", 2 * 86400),
        ]
        self._fetch()
        self.assertEqual([p for p in stale if p.exists()], [])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["geoip.dat", "geosite.dat"])

    def test_recent_staging_file_of_a_running_fetch_is_kept(self) -> None:
        running = self._file(f".geoip.dat.123.{_HEX}.partial", 60)
        self._fetch()
        self.assertTrue(running.exists())

    def test_other_files_are_never_removed(self) -> None:
        others = [
            self._file(name, 30 * 86400)
            for name in (
                "notes.partial",
                ".geoip.dat.partial",
                f"geoip.dat.123.{_HEX}.partial",
                f".other.dat.123.{_HEX}.partial",
                f".geoip.dat.123.{_HEX}.partial.keep",
            )
        ]
        directory = self.out / f".geoip.dat.9.{_HEX}.partial"
        directory.mkdir()
        os.utime(directory, (0, 0))
        self._fetch()
        self.assertEqual([p.name for p in others if not p.exists()], [])
        self.assertTrue(directory.is_dir())


if __name__ == "__main__":
    unittest.main()
