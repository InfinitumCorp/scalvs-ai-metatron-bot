"""Saving the toggle: owner-only from creation, on disk before the swap."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scalvs_metatron.settings import SettingsError, read_settings, set_geo_routing


class SettingsWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.target = self.directory / "settings.json"
        self.original = json.dumps({"geo_routing": False, "other": "kept"})
        self.target.write_text(self.original, encoding="utf-8")

    def leftovers(self) -> list[str]:
        return [path.name for path in self.directory.glob("*.tmp")]

    @unittest.skipIf(os.name == "nt", "Windows does not keep POSIX mode bits")
    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_special_file_is_refused_and_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory) / "fifo"
            os.mkfifo(fifo)
            link = Path(directory) / "link"
            link.symlink_to(fifo)
            for target in (fifo, link):
                with self.subTest(target=target.name):
                    with self.assertRaisesRegex(SettingsError, "not a regular file"):
                        set_geo_routing(True, target)
                    self.assertTrue(stat.S_ISFIFO(os.stat(fifo).st_mode))
                    self.assertTrue(link.is_symlink())
                    # No lock or temporary file is left beside it either.
                    self.assertEqual(sorted(os.listdir(directory)), ["fifo", "link"])

    def test_save_never_writes_a_file_too_large_to_read_back(self) -> None:
        # Readable as stored, but each two-byte letter is saved as \uXXXX.
        original = json.dumps({"other": "\u044f" * 200_000}, ensure_ascii=False)
        self.target.write_text(original, encoding="utf-8")
        self.assertEqual(len(read_settings(self.target)["other"]), 200_000)
        with self.assertRaisesRegex(SettingsError, "too large to rewrite"):
            set_geo_routing(True, self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), original)
        self.assertEqual(self.leftovers(), [])

    @unittest.skipIf(os.name == "nt", "Windows does not keep POSIX mode bits")
    def test_temporary_file_is_never_readable_by_others(self) -> None:
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        # Without chmod, only the mode given at creation protects the file.
        with mock.patch("os.chmod"):
            set_geo_routing(True, self.target)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)

    def test_contents_are_synced_before_the_swap(self) -> None:
        synced: list[str] = []

        def record(descriptor: int) -> None:
            self.assertEqual(self.target.read_text(encoding="utf-8"), self.original)
            synced.extend(self.leftovers())

        with mock.patch("os.fsync", side_effect=record):
            set_geo_routing(True, self.target)
        self.assertEqual(len(synced), 1)
        saved = json.loads(self.target.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"geo_routing": True, "other": "kept"})

    def test_failed_sync_keeps_the_old_file(self) -> None:
        with mock.patch("os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(SettingsError):
                set_geo_routing(True, self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), self.original)
        self.assertEqual(self.leftovers(), [])

    def test_interrupted_save_leaves_no_temporary_file(self) -> None:
        with mock.patch("os.fsync", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                set_geo_routing(True, self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), self.original)
        self.assertEqual(self.leftovers(), [])


if __name__ == "__main__":
    unittest.main()
