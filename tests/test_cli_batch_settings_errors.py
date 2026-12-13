"""Batch mode (`--input`) when the settings file or INFINITUM_GEO_ENABLED is broken.

The toggle is resolved once before the first line is read, so a broken
toggle must fail the whole batch up front: exit 1, one `error:` line, no
per-line results on stdout, no traceback, and the settings file untouched.
A one-shot process flag skips the file, as for single-record calls.
"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron.cli import main
from scalvs_metatron.settings import ENV_GEO_ENABLED

_ENV = (
    ENV_GEO_ENABLED,
    "SCALVS_GEO_DATA_DIR",
    "SCALVS_GEO_LOCKFILE",
    "SCALVS_METATRON_ROOT",
    "SCALVS_METATRON_CONFIG",
)

_BROKEN_FILES: dict[str, bytes] = {
    "bad json": b"{not json",
    "bad utf-8": b'{"geo_routing": "\xff\xfe"}',
    "json array": b"[true]",
    "string toggle": b'{"geo_routing": "on"}',
    "null toggle": b'{"geo_routing": null}',
    "too deep": b"[" * 100_000 + b"]" * 100_000,
}

_BAD_ENV = ("maybe", "2", "on off")

_RECORDS = (
    b'{"ip": "192.0.2.1"}\n'
    b'{"domain": "example.com"}\n'
    b"not json\n"
)


class _StdinBytes:
    """Stand-in for sys.stdin exposing a binary ``buffer``."""

    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)


def _run(argv: list[str], stdin: bytes | None = None) -> tuple[int, str, str]:
    stdout, stderr = StringIO(), StringIO()
    patch = (
        mock.patch.object(sys, "stdin", _StdinBytes(stdin))
        if stdin is not None
        else mock.patch.object(sys, "stdin", sys.stdin)
    )
    with patch, redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class _BatchEnvTest(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {name: os.environ.get(name) for name in _ENV}
        for name in _ENV:
            os.environ.pop(name, None)
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = self.root / "settings.json"
        data = self.root / "data"
        data.mkdir()
        os.environ["SCALVS_GEO_DATA_DIR"] = str(data)
        self.input = self.root / "records.jsonl"
        self.input.write_bytes(_RECORDS)

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.tmp.cleanup()

    def _invocations(self):
        config = ["--config", str(self.config)]
        for command in ("annotate", "policy"):
            yield [command, *config, "--input", str(self.input)], None
            yield [command, *config, "--input", "-"], _RECORDS

    def assertOneLineError(self, argv, code, stdout, stderr) -> None:
        self.assertEqual(code, 1, argv)
        self.assertEqual(stdout, "", argv)
        lines = stderr.splitlines()
        self.assertEqual(len(lines), 1, (argv, stderr))
        self.assertTrue(lines[0].startswith("error: "), (argv, stderr))
        self.assertNotIn("Traceback", stderr)
        # The failure is about the toggle, not about any input line.
        self.assertNotIn("line ", lines[0], (argv, stderr))


class BatchBrokenSettingsFileTest(_BatchEnvTest):
    def test_batch_fails_before_reading_any_line(self) -> None:
        for name, raw in _BROKEN_FILES.items():
            self.config.write_bytes(raw)
            for argv, stdin in self._invocations():
                with self.subTest(case=name, argv=argv[0], input=argv[-1]):
                    code, out, err = _run(argv, stdin)
                    self.assertOneLineError(argv, code, out, err)
                    self.assertTrue(
                        "settings file" in err or "geo_routing" in err, err
                    )
                    self.assertEqual(self.config.read_bytes(), raw)

    def test_settings_path_is_a_directory(self) -> None:
        self.config.mkdir()
        for argv, stdin in self._invocations():
            with self.subTest(argv=argv[0], input=argv[-1]):
                code, out, err = _run(argv, stdin)
                self.assertOneLineError(argv, code, out, err)
                self.assertIn("directory", err)

    def test_process_flag_skips_a_broken_file(self) -> None:
        self.config.write_bytes(_BROKEN_FILES["bad json"])
        for argv, stdin in self._invocations():
            argv = [*argv, "--no-geo-routing"]
            with self.subTest(argv=argv[0], input=argv[-2]):
                code, out, err = _run(argv, stdin)
                # Two good records answered, the bad line reported by number.
                self.assertEqual(code, 1)
                results = [json.loads(line) for line in out.splitlines()]
                self.assertEqual(len(results), 2)
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertTrue(err.startswith("error: line 3: "), err)
                self.assertEqual(
                    self.config.read_bytes(), _BROKEN_FILES["bad json"]
                )


class BatchBadEnvironmentTest(_BatchEnvTest):
    def test_batch_fails_before_reading_any_line(self) -> None:
        self.config.write_text('{"geo_routing": false}', encoding="utf-8")
        for raw in _BAD_ENV:
            os.environ[ENV_GEO_ENABLED] = raw
            for argv, stdin in self._invocations():
                with self.subTest(value=raw, argv=argv[0], input=argv[-1]):
                    code, out, err = _run(argv, stdin)
                    self.assertOneLineError(argv, code, out, err)
                    self.assertIn(ENV_GEO_ENABLED, err)

    def test_process_flag_overrides_a_bad_environment_value(self) -> None:
        os.environ[ENV_GEO_ENABLED] = "maybe"
        argv = ["annotate", "--config", str(self.config), "--input",
                str(self.input), "--no-geo-routing"]
        code, out, err = _run(argv)
        self.assertEqual(code, 1)  # line 3 is not JSON
        self.assertEqual(len(out.splitlines()), 2)
        self.assertTrue(err.startswith("error: line 3: "), err)


if __name__ == "__main__":
    unittest.main()
