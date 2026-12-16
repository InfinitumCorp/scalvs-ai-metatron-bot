"""A filesystem that cannot lock files (NFS without lockd, some FUSE mounts)."""

from __future__ import annotations

import errno
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scalvs_metatron.cli import main
from scalvs_metatron.settings import (
    ENV_GEO_ENABLED,
    SettingsError,
    saved_geo_routing,
    set_geo_routing,
)


@unittest.skipIf(os.name == "nt", "fcntl locking is POSIX only")
class NoLockingFilesystemTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "settings.json"
        self.original = b'{"geo_routing": false, "other": 1}\n'
        self.path.write_bytes(self.original)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(ENV_GEO_ENABLED, None)

    def _without_locking(self, code: int):
        return mock.patch("fcntl.flock", side_effect=OSError(code, os.strerror(code)))

    def test_reading_works_without_a_lock(self) -> None:
        for code in (errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOSYS):
            with self.subTest(errno=errno.errorcode[code]), self._without_locking(code):
                self.assertFalse(saved_geo_routing(self.path))

    def test_default_path_commands_still_run(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with self._without_locking(errno.ENOLCK):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["policy", "--config", str(self.path)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue()), {"route": "default"})

    def test_saving_is_refused_and_says_why(self) -> None:
        with self._without_locking(errno.ENOLCK):
            with self.assertRaises(SettingsError) as caught:
                set_geo_routing(True, self.path)
        self.assertIn("cannot be written", str(caught.exception))
        self.assertIn(os.strerror(errno.ENOLCK), str(caught.exception))
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_a_lock_held_by_another_process_is_still_respected(self) -> None:
        with self._without_locking(errno.EAGAIN):
            with mock.patch("scalvs_metatron.settings._LOCK_TIMEOUT_SECONDS", 0):
                with self.assertRaises(SettingsError):
                    saved_geo_routing(self.path)


if __name__ == "__main__":
    unittest.main()
