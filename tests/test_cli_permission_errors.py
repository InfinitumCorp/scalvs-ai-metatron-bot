"""A path that may not be searched is an error, not a traceback or "absent".

EACCES is injected at ``Path.stat`` so the tests also hold when run as root,
where ``chmod 000`` denies nothing.
"""

from __future__ import annotations

import errno
import json
import os
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from scalvs_metatron.geo_fetch import GeoFetchError, fetch_datasets
from scalvs_metatron.paths import stat_or_none
from tests import test_cli
from tests.test_cli import run


@contextmanager
def _denied(locked: Path):
    """Refuse to stat anything under ``locked``, as ``chmod 000`` would."""
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if locked in self.parents:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_stat(self, *args, **kwargs)

    with mock.patch.object(Path, "stat", stat):
        yield


# Import the module, not the class, so the loader does not collect CliTest here.
class PermissionErrorTest(test_cli.CliTest):
    def _assert_one_error(self, code: int, out: str, err: str, text: str) -> None:
        self.assertEqual(code, 1, err)
        self.assertEqual(out, "")
        self.assertEqual(err.count("\n"), 1, err)
        self.assertTrue(err.startswith("error: "), err)
        self.assertIn(text, err)

    def test_settings_file_that_cannot_be_checked(self) -> None:
        locked = Path(self.tmp.name) / "locked"
        config = str(locked / "settings.json")
        for argv in (
            ["settings", "--config", config],
            ["settings", "--config", config, "--json"],
            ["status", "--config", config],
            ["annotate", "--config", config, "--ip", "192.0.2.1"],
            ["policy", "--config", config, "--ip", "192.0.2.1"],
        ):
            with self.subTest(argv=argv), _denied(locked):
                self._assert_one_error(*run(argv), "settings file cannot be read")

    def test_dataset_directory_that_cannot_be_searched(self) -> None:
        data = self._install_sample_datasets()
        with _denied(data):
            code, out, err = run(["status", "--config", self.config, "--json"])
            self.assertEqual(code, 1, err)
            self.assertEqual(err, "")
            self.assertEqual(
                [item["state"] for item in json.loads(out)["datasets"]],
                ["unreadable", "unreadable"],
            )
            self._assert_one_error(
                *run(
                    ["policy", "--config", self.config, "--geo-routing", "--ip", "192.0.2.1"]
                ),
                "geo dataset geoip.dat cannot be read",
            )

    def test_lockfile_that_cannot_be_checked(self) -> None:
        self._install_sample_datasets()
        locked = Path(self.tmp.name) / "locked"
        os.environ["SCALVS_GEO_LOCKFILE"] = str(locked / "geo.lock.json")
        with _denied(locked):
            self._assert_one_error(
                *run(
                    ["annotate", "--config", self.config, "--geo-routing", "--ip", "192.0.2.1"]
                ),
                "geo lockfile cannot be read",
            )

    def test_fetch_reports_an_existing_dataset_it_cannot_check(self) -> None:
        data = self._install_sample_datasets()
        lock = Path(os.environ["SCALVS_GEO_LOCKFILE"])
        entry = {"sha256": "0" * 64, "asset": "geoip.dat", "save_as": "geoip.dat",
                 "sha256_url": "unused", "url": "unused", "tag": "t"}

        class SumOnly:
            def read_text(self, url: str) -> str:
                return f"{entry['sha256']}  geoip.dat\n"

            def download(self, url: str, dest: Path) -> None:
                raise AssertionError("must stop before downloading")

        # The sample lockfile is not one fetch accepts, so supply the entry.
        with mock.patch(
            "scalvs_metatron.geo_fetch.load_lock", return_value={"datasets": [entry]}
        ), _denied(data), self.assertRaisesRegex(
            GeoFetchError, "existing geoip.dat cannot be read"
        ):
            fetch_datasets(lock, data, transport=SumOnly())

    def test_stat_or_none_separates_absent_from_unreadable(self) -> None:
        root = Path(self.tmp.name)
        plain = root / "plain"
        plain.write_bytes(b"x")
        self.assertIsNotNone(stat_or_none(plain))
        self.assertIsNone(stat_or_none(root / "absent"))
        self.assertIsNone(stat_or_none(plain / "below-a-file"))
        self.assertIsNone(stat_or_none(root / "nul\0byte"))
        with _denied(root), self.assertRaises(PermissionError):
            stat_or_none(plain)
