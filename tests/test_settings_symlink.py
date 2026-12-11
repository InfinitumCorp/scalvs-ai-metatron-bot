"""Saving the toggle through a symlinked settings file."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron.settings import set_geo_routing


class SymlinkedSettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "dotfiles").mkdir()
        self.real = self.root / "dotfiles" / "settings.json"
        self.real.write_text('{"keep": 1}', encoding="utf-8")
        self.link = self.root / "settings.json"

    def test_write_updates_the_target_and_keeps_the_link(self) -> None:
        try:
            os.symlink(self.real, self.link)
        except OSError as exc:
            self.skipTest(f"symlinks are not available: {exc}")
        set_geo_routing(True, self.link)
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(
            json.loads(self.real.read_text(encoding="utf-8")),
            {"geo_routing": True, "keep": 1},
        )

    def test_write_goes_to_the_resolved_path(self) -> None:
        # Simulated link, so this also runs where symlinks need extra rights.
        self.link.write_text("{}", encoding="utf-8")
        with mock.patch.object(
            Path, "is_symlink", autospec=True, side_effect=lambda p: p == self.link
        ), mock.patch("os.path.realpath", return_value=str(self.real)):
            set_geo_routing(True, self.link)
        self.assertEqual(self.link.read_text(encoding="utf-8"), "{}")
        self.assertTrue(json.loads(self.real.read_text(encoding="utf-8"))["geo_routing"])
        self.assertEqual(list(self.root.rglob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
