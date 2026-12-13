"""An empty path argument is a usage error, never a silent default."""

from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from scalvs_metatron.cli import main


class EmptyPathArgumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "settings.json"
        # If the fallback ever returns, it lands here and not on a real file.
        patcher = mock.patch.dict(
            os.environ, {"SCALVS_METATRON_CONFIG": str(self.config)}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _usage_error(self, argv: list[str]) -> None:
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                main(argv)
        self.assertEqual(caught.exception.code, 2, argv)
        self.assertEqual(out.getvalue(), "", argv)
        self.assertIn("path must not be empty", err.getvalue(), argv)

    def test_empty_config_does_not_touch_default_settings(self) -> None:
        for argv in (
            ["settings", "--config", "", "--geo-routing", "on"],
            ["settings", "--config="],
            ["status", "--config", ""],
            ["annotate", "--config", "", "--ip", "192.0.2.1"],
            ["policy", "--config", "", "--ip", "192.0.2.1"],
        ):
            with self.subTest(argv=argv):
                self._usage_error(argv)
                self.assertFalse(self.config.exists())

    def test_empty_fetch_paths_are_rejected_before_fetching(self) -> None:
        for argv in (["fetch", "--dest", ""], ["fetch", "--lock", ""]):
            with self.subTest(argv=argv):
                with mock.patch("scalvs_metatron.cli.fetch_datasets") as fetch:
                    self._usage_error(argv)
                fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
