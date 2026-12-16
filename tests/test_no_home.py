"""A user with no home directory: no passwd entry and HOME unset."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scalvs_metatron import cli, geo_fetch, paths

_CLEARED = (
    "INFINITUM_GEO_ENABLED",
    "SCALVS_METATRON_CONFIG",
    "SCALVS_METATRON_ROOT",
    "SCALVS_GEO_DATA_DIR",
    "SCALVS_GEO_LOCKFILE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
)


class NoHomeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in _CLEARED:
            os.environ.pop(name, None)
        # What pathlib raises when neither HOME nor passwd names one.
        home = mock.patch.object(
            Path, "home", side_effect=RuntimeError("Could not determine home directory.")
        )
        home.start()
        self.addCleanup(home.stop)

    def _run(self, entry, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = entry(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_xdg_variables_need_no_home(self) -> None:
        os.environ["XDG_CONFIG_HOME"] = str(self.base / "config")
        os.environ["XDG_DATA_HOME"] = str(self.base / "data")
        code, stdout, stderr = self._run(cli.main, ["policy", "--ip", "192.0.2.1"])
        self.assertEqual((code, stdout, stderr), (0, '{"route":"default"}\n', ""))
        with mock.patch.object(paths, "source_root", return_value=None):
            self.assertEqual(
                paths.geo_data_dir(), self.base / "data" / "scalvs-metatron" / "geo"
            )

    def test_settings_default_is_an_error_that_names_the_way_out(self) -> None:
        for argv in (
            ["policy", "--ip", "192.0.2.1"],
            ["settings"],
            ["settings", "--geo-routing", "on"],
            ["status"],
        ):
            with self.subTest(argv=argv):
                code, stdout, stderr = self._run(cli.main, argv)
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn("error: no home directory", stderr)
                self.assertIn("SCALVS_METATRON_CONFIG", stderr)

    def test_dataset_default_is_an_error_that_names_the_way_out(self) -> None:
        with mock.patch.object(paths, "source_root", return_value=None):
            for entry, argv in ((cli.main, ["fetch"]), (geo_fetch.main, [])):
                with self.subTest(argv=argv):
                    code, stdout, stderr = self._run(entry, argv)
                    self.assertEqual((code, stdout), (1, ""))
                    self.assertIn("error: no home directory", stderr)
                    self.assertIn("SCALVS_GEO_DATA_DIR", stderr)

    def test_fetch_script_with_a_destination_needs_no_home(self) -> None:
        dest = self.base / "geo"
        with mock.patch.object(paths, "source_root", return_value=None), \
                mock.patch.object(geo_fetch, "fetch_datasets") as fetch:
            code, _, stderr = self._run(geo_fetch.main, ["--dest", str(dest)])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(fetch.call_args.args[1], dest)


if __name__ == "__main__":
    unittest.main()
