"""Lockfile and dataset locations, in a checkout and when installed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron import paths

ROOT = Path(__file__).resolve().parents[1]
_OVERRIDES = (
    "SCALVS_METATRON_ROOT",
    "SCALVS_GEO_DATA_DIR",
    "SCALVS_GEO_LOCKFILE",
    "XDG_DATA_HOME",
    "PYTHONPATH",
)


def _clean_env(**extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in _OVERRIDES}
    env.update(extra)
    return env


def _resolve(python_path: Path, cwd: Path, **extra: str) -> dict:
    code = (
        "import json; from scalvs_metatron import paths; "
        "print(json.dumps({'lock': str(paths.geo_lock_path()), "
        "'data': str(paths.geo_data_dir())}))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=cwd,
        env=_clean_env(PYTHONPATH=str(python_path), **extra),
        capture_output=True,
        text=True,
        check=True,
    )
    return {key: Path(value) for key, value in json.loads(done.stdout).items()}


class PathsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bundled_lockfile_matches_the_repository_lockfile(self) -> None:
        bundled = ROOT / "scalvs_metatron" / "geo.lock.json"
        pinned = ROOT / "data" / "geo.lock.json"
        self.assertEqual(
            json.loads(bundled.read_text(encoding="utf-8")),
            json.loads(pinned.read_text(encoding="utf-8")),
        )

    def test_checkout_uses_its_own_data_directory(self) -> None:
        found = _resolve(ROOT, self.base)
        self.assertEqual(found["lock"], ROOT / "data" / "geo.lock.json")
        self.assertEqual(found["data"], ROOT / "data" / "geo")

    def test_installed_package_uses_bundled_pins_not_the_working_directory(self) -> None:
        site = self.base / "site"
        shutil.copytree(
            ROOT / "scalvs_metatron",
            site / "scalvs_metatron",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        elsewhere = self.base / "elsewhere"
        (elsewhere / "data").mkdir(parents=True)
        (elsewhere / "data" / "geo.lock.json").write_text("{}", encoding="utf-8")
        share = self.base / "share"
        found = _resolve(site, elsewhere, XDG_DATA_HOME=str(share))
        self.assertEqual(found["lock"], site / "scalvs_metatron" / "geo.lock.json")
        self.assertEqual(found["data"], share / "scalvs-metatron" / "geo")

    def test_fetch_script_honors_the_data_directory_override(self) -> None:
        # A missing lockfile stops the script before any network access.
        missing = self.base / "missing.lock.json"
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "fetch_geo_data.py")],
            cwd=self.base,
            env=_clean_env(SCALVS_GEO_LOCKFILE=str(missing)),
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("missing.lock.json", done.stderr)


class XdgBaseTest(unittest.TestCase):
    def test_relative_xdg_directories_are_ignored(self) -> None:
        home = Path.home()
        env = {"XDG_CONFIG_HOME": "rel-config", "XDG_DATA_HOME": "rel-data"}
        with mock.patch.dict(os.environ, env), mock.patch.object(
            paths, "source_root", return_value=None
        ):
            for key in ("SCALVS_METATRON_CONFIG", "SCALVS_GEO_DATA_DIR"):
                os.environ.pop(key, None)
            self.assertEqual(
                paths.settings_path(),
                home / ".config" / "scalvs-metatron" / "settings.json",
            )
            self.assertEqual(
                paths.geo_data_dir(),
                home / ".local" / "share" / "scalvs-metatron" / "geo",
            )

    def test_absolute_xdg_directories_are_used(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            env = {"XDG_CONFIG_HOME": str(base / "c"), "XDG_DATA_HOME": str(base / "d")}
            with mock.patch.dict(os.environ, env), mock.patch.object(
                paths, "source_root", return_value=None
            ):
                for key in ("SCALVS_METATRON_CONFIG", "SCALVS_GEO_DATA_DIR"):
                    os.environ.pop(key, None)
                self.assertEqual(
                    paths.settings_path(),
                    base / "c" / "scalvs-metatron" / "settings.json",
                )
                self.assertEqual(
                    paths.geo_data_dir(), base / "d" / "scalvs-metatron" / "geo"
                )


class RetryWhileLockedTest(unittest.TestCase):
    def test_retries_until_the_file_can_be_opened(self) -> None:
        read = mock.Mock(side_effect=[PermissionError(), PermissionError(), b"ok"])
        self.assertEqual(paths.retry_while_locked(read), b"ok")
        self.assertEqual(read.call_count, 3)

    def test_gives_up_on_a_file_that_stays_locked(self) -> None:
        read = mock.Mock(side_effect=PermissionError("locked"))
        with mock.patch.object(paths, "_LOCKED_READ_TIMEOUT_SECONDS", 0.1):
            with self.assertRaises(PermissionError):
                paths.retry_while_locked(read)
        self.assertGreater(read.call_count, 1)

    def test_other_errors_are_not_retried(self) -> None:
        read = mock.Mock(side_effect=FileNotFoundError())
        with self.assertRaises(FileNotFoundError):
            paths.retry_while_locked(read)
        self.assertEqual(read.call_count, 1)


if __name__ == "__main__":
    unittest.main()
