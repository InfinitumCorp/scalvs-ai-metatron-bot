"""Persisted geo-routing toggle."""

from __future__ import annotations

import json
import os
import stat
import unittest
from unittest import mock
from pathlib import Path
from tempfile import TemporaryDirectory

from scalvs_metatron.settings import (
    ENV_GEO_ENABLED,
    SettingsError,
    describe_geo_routing,
    is_geo_enabled,
    read_settings,
    saved_geo_routing,
    set_geo_routing,
)


class SettingsTest(unittest.TestCase):
    def test_unwritable_config_parent_raises_settings_error(self) -> None:
        with TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("x", encoding="utf-8")
            nested = blocker / "settings.json"
            self.assertFalse(nested.exists())
            with self.assertRaises(SettingsError):
                set_geo_routing(True, nested)
            self.assertFalse(nested.exists())

    def test_write_creates_missing_config_directories(self) -> None:
        """The config directory itself may not exist yet; set_geo_routing
        must create it (parents included) before staging the file.
        """
        with TemporaryDirectory() as tmp:
            nested = Path(tmp) / "a" / "b" / "settings.json"
            set_geo_routing(True, nested)
            self.assertTrue(saved_geo_routing(nested))

    def test_unreadable_config_file_raises_settings_error(self) -> None:
        with TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            settings_file.write_text("{}", encoding="utf-8")
            # Simulate an existing file that becomes unreadable at read time.
            with mock.patch.object(
                Path, "read_text", side_effect=PermissionError("denied")
            ):
                with self.assertRaises(SettingsError) as caught:
                    read_settings(settings_file)
                self.assertIn("cannot be read", str(caught.exception))
                with self.assertRaises(SettingsError):
                    saved_geo_routing(settings_file)

    def setUp(self) -> None:
        self._env = os.environ.get(ENV_GEO_ENABLED)
        os.environ.pop(ENV_GEO_ENABLED, None)
        self.tmp = TemporaryDirectory()
        self.config = Path(self.tmp.name) / "settings.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()
        if self._env is None:
            os.environ.pop(ENV_GEO_ENABLED, None)
        else:
            os.environ[ENV_GEO_ENABLED] = self._env

    def test_missing_file_is_off(self) -> None:
        self.assertFalse(saved_geo_routing(self.config))
        self.assertFalse(is_geo_enabled(config_path=self.config))
        state = describe_geo_routing(config_path=self.config)
        self.assertEqual(state["source"], "default")
        self.assertFalse(state["effective"])

    def test_persist_round_trip_and_file_mode(self) -> None:
        set_geo_routing(True, self.config)
        self.assertTrue(saved_geo_routing(self.config))
        # chmod(0o600) is a real, verifiable result on POSIX. Windows does not
        # round-trip POSIX permission bits through stat (the file reports
        # 0o666 there), so the restrictive-mode guarantee is asserted only
        # where the platform honors it.
        if os.name != "nt":
            mode = stat.S_IMODE(self.config.stat().st_mode)
            self.assertEqual(mode, 0o600)
        stored = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(stored["geo_routing"], True)
        set_geo_routing(False, self.config)
        self.assertFalse(is_geo_enabled(config_path=self.config))
        self.assertEqual(describe_geo_routing(config_path=self.config)["source"], "config")

    def test_atomic_write_leaves_no_temporary_file(self) -> None:
        set_geo_routing(True, self.config)
        # The sidecar .lock file (cross-process write lock) is expected to
        # remain; no staged *.tmp file may survive a completed write.
        leftovers = [
            name for name in self.config.parent.iterdir()
            if name.name != self.config.name
            and name.name != self.config.name + ".lock"
        ]
        self.assertEqual(leftovers, [])

    def test_concurrent_writers_all_succeed(self) -> None:
        """Concurrent set_geo_routing calls must not collide on the staging
        file. A fixed "<name>.tmp" made writers truncate or remove each
        other's temp file, so most concurrent writes failed with
        SettingsError and one could win with torn content.
        """
        import threading

        errors: list[BaseException] = []

        def writer(value: bool) -> None:
            try:
                set_geo_routing(value, self.config)
            except BaseException as exc:  # pragma: no cover - collected below
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i % 2 == 0,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        stored = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertIn(stored["geo_routing"], (True, False))
        leftovers = [
            name for name in self.config.parent.iterdir()
            if name.name != self.config.name
            and name.name != self.config.name + ".lock"
        ]
        self.assertEqual(leftovers, [])

    def test_preserves_other_keys(self) -> None:
        self.config.write_text('{"theme": "mono"}\n', encoding="utf-8")
        set_geo_routing(True, self.config)
        stored = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(stored["theme"], "mono")
        self.assertTrue(stored["geo_routing"])

    def test_environment_and_flag_precedence(self) -> None:
        set_geo_routing(True, self.config)
        os.environ[ENV_GEO_ENABLED] = "off"
        self.assertFalse(is_geo_enabled(config_path=self.config))
        self.assertEqual(
            describe_geo_routing(config_path=self.config)["source"],
            "environment",
        )
        self.assertTrue(is_geo_enabled(config_path=self.config, flag=True))
        self.assertEqual(
            describe_geo_routing(config_path=self.config, flag=True)["source"],
            "flag",
        )
        os.environ[ENV_GEO_ENABLED] = "on"
        set_geo_routing(False, self.config)
        self.assertTrue(is_geo_enabled(config_path=self.config))

    def test_invalid_environment_value(self) -> None:
        os.environ[ENV_GEO_ENABLED] = "maybe"
        with self.assertRaises(SettingsError):
            is_geo_enabled(config_path=self.config)

    def test_non_boolean_saved_value(self) -> None:
        self.config.write_text('{"geo_routing": "on"}\n', encoding="utf-8")
        with self.assertRaises(SettingsError):
            saved_geo_routing(self.config)

    def test_utf8_bom_is_accepted_and_dropped_on_write(self) -> None:
        self.config.write_bytes(b'\xef\xbb\xbf{"geo_routing": true, "theme": "mono"}')
        self.assertTrue(saved_geo_routing(self.config))
        set_geo_routing(False, self.config)
        self.assertFalse(self.config.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(read_settings(self.config)["theme"], "mono")

    def test_directory_as_config_is_an_error_not_silently_off(self) -> None:
        with self.assertRaises(SettingsError) as caught:
            saved_geo_routing(Path(self.tmp.name))
        self.assertIn("directory", str(caught.exception))

    def test_read_works_when_the_lock_file_cannot_be_opened(self) -> None:
        self.config.write_text('{"geo_routing": true}', encoding="utf-8")
        # A directory in the lock file's place makes open() fail on every
        # platform, like a read-only config directory does.
        self.config.with_name(self.config.name + ".lock").mkdir()
        self.assertTrue(saved_geo_routing(self.config))
        with self.assertRaises(SettingsError):
            set_geo_routing(False, self.config)

    def test_settings_too_deep_to_rewrite_is_an_error_and_left_alone(self) -> None:
        original = b'{"geo_routing": false}'
        self.config.write_bytes(original)
        with mock.patch("json.dumps", side_effect=RecursionError):
            with self.assertRaises(SettingsError) as caught:
                set_geo_routing(True, self.config)
        self.assertIn("nested too deeply", str(caught.exception))
        self.assertEqual(self.config.read_bytes(), original)

    def test_invalid_utf8_settings_file(self) -> None:
        self.config.write_bytes(b'\xff\xfe{"geo_routing": true}')
        with self.assertRaises(SettingsError) as caught:
            read_settings(self.config)
        self.assertIn("not valid UTF-8", str(caught.exception))
        with self.assertRaises(SettingsError):
            saved_geo_routing(self.config)
