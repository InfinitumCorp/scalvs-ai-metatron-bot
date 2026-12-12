"""CLI exit codes for `status` and `fetch` when the geo lockfile is broken.

Every case must exit 1 with a one-line `error:` message, never a traceback,
never claim the datasets are ready, and never touch the network.
"""

from __future__ import annotations

import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron import geo_fetch
from scalvs_metatron.cli import main
from scalvs_metatron.settings import ENV_GEO_ENABLED

_ENV = (
    ENV_GEO_ENABLED,
    "SCALVS_GEO_DATA_DIR",
    "SCALVS_GEO_LOCKFILE",
    "SCALVS_METATRON_ROOT",
    "SCALVS_METATRON_CONFIG",
)

_PINNED = Path(geo_fetch.__file__).with_name("geo.lock.json")


def _run(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


def _pinned_lock() -> dict:
    return json.loads(_PINNED.read_text(encoding="utf-8"))


class BrokenLockfileCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {name: os.environ.get(name) for name in _ENV}
        for name in _ENV:
            os.environ.pop(name, None)
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = str(self.root / "settings.json")
        self.data = self.root / "data"
        self.data.mkdir()
        self.lock = self.root / "geo.lock.json"
        os.environ["SCALVS_GEO_DATA_DIR"] = str(self.data)
        os.environ["SCALVS_GEO_LOCKFILE"] = str(self.lock)
        # Any attempt to reach the network fails the test.
        patcher = mock.patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("network used with a broken lockfile"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.tmp.cleanup()

    def _broken_lockfiles(self) -> dict[str, tuple[object, str]]:
        """Name -> (contents or a callable that creates the file, expected text)."""
        reordered = _pinned_lock()
        reordered["datasets"].reverse()
        traversal = _pinned_lock()
        traversal["datasets"][0]["save_as"] = "../geoip.dat"
        bad_digest = _pinned_lock()
        bad_digest["datasets"][0]["sha256"] = "not-a-digest"
        return {
            "missing": (None, "not found"),
            "directory": (lambda: self.lock.mkdir(), "cannot be read"),
            "not json": (b"{not json", "not valid JSON"),
            "not utf-8": (b"\xff\xfe\x00{", "not valid UTF-8"),
            "too deep": (b"[" * 100000 + b"]" * 100000, "lockfile"),
            "oversized": (b" " * (geo_fetch._MAX_LOCK_BYTES + 1), "larger than"),
            "not an object": (b"[]", "datasets list"),
            "no datasets": (b'{"datasets": []}', "does not list any datasets"),
            "entry not object": (b'{"datasets": [1]}', "must be an object"),
            "reordered": (json.dumps(reordered).encode(), "geoip.dat and then geosite.dat"),
            "path traversal": (json.dumps(traversal).encode(), "saved as ../geoip.dat"),
            "bad digest": (json.dumps(bad_digest).encode(), "sha256"),
        }

    def _install(self, contents: object) -> None:
        if self.lock.is_dir():
            self.lock.rmdir()
        elif self.lock.exists():
            self.lock.unlink()
        if callable(contents):
            contents()
        elif contents is not None:
            self.lock.write_bytes(contents)

    def _assert_clean_failure(self, case: str, code: int, out: str, err: str, expected: str) -> None:
        self.assertEqual(code, 1, f"{case}: {out!r} {err!r}")
        self.assertTrue(err.startswith("error: "), f"{case}: {err!r}")
        self.assertIn(expected, err, case)
        self.assertNotIn("Traceback", err, case)
        self.assertEqual(err.count("\n"), 1, f"{case}: {err!r}")
        self.assertNotIn("ready: yes", out, case)

    def test_status_exits_1_on_every_broken_lockfile(self) -> None:
        for case, (contents, expected) in self._broken_lockfiles().items():
            with self.subTest(case=case):
                self._install(contents)
                code, out, err = _run(["status", "--config", self.config])
                self._assert_clean_failure(case, code, out, err, expected)

    def test_fetch_exits_1_on_every_broken_lockfile(self) -> None:
        for case, (contents, expected) in self._broken_lockfiles().items():
            with self.subTest(case=case):
                self._install(contents)
                code, out, err = _run(
                    ["fetch", "--lock", str(self.lock), "--dest", str(self.data)]
                )
                self._assert_clean_failure(case, code, out, err, expected)
                self.assertEqual(out, "", case)
                self.assertEqual(list(self.data.iterdir()), [], case)

    def test_pinned_lockfile_reports_missing_datasets_not_an_error(self) -> None:
        self.lock.write_bytes(_PINNED.read_bytes())
        code, out, err = _run(["status", "--config", self.config])
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        self.assertIn("geoip.dat: missing", out)
        self.assertIn("geosite.dat: missing", out)
        self.assertIn("ready: no", out)


if __name__ == "__main__":
    unittest.main()
