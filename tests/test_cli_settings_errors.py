"""CLI exit codes when the settings file or INFINITUM_GEO_ENABLED is broken.

Every command that reads the toggle (settings, status, annotate, policy) must
exit 1 with a single `error:` line, never a traceback, never print a toggle
state or a result, and never rewrite a settings file it could not parse.
"""

from __future__ import annotations

import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from scalvs_metatron.cli import main
from scalvs_metatron.settings import ENV_GEO_ENABLED

_ENV = (
    ENV_GEO_ENABLED,
    "SCALVS_GEO_DATA_DIR",
    "SCALVS_GEO_LOCKFILE",
    "SCALVS_METATRON_ROOT",
    "SCALVS_METATRON_CONFIG",
)

# name -> raw bytes written to the settings file
_BROKEN_FILES: dict[str, bytes] = {
    "bad json": b"{not json",
    "bad utf-8": b'{"geo_routing": "\xff\xfe"}',
    "json array": b"[true]",
    "json string": b'"on"',
    "string toggle": b'{"geo_routing": "on"}',
    "integer toggle": b'{"geo_routing": 1}',
    "null toggle": b'{"geo_routing": null}',
    "too deep": b"[" * 100_000 + b"]" * 100_000,
    "over 1 MiB": b'{"pad": "' + b"x" * (1024 * 1024) + b'"}',
}

_BAD_ENV = ("maybe", "2", "enabled", "on off")


def _run(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class _CliEnvTest(unittest.TestCase):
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

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.tmp.cleanup()

    def _commands(self) -> list[list[str]]:
        config = ["--config", str(self.config)]
        return [
            ["settings", *config],
            ["status", *config],
            ["annotate", *config, "--ip", "192.0.2.1"],
            ["policy", *config, "--domain", "example.com"],
        ]

    def assertOneLineError(self, argv, code, stdout, stderr) -> None:
        self.assertEqual(code, 1, argv)
        self.assertEqual(stdout, "", argv)
        lines = stderr.splitlines()
        self.assertEqual(len(lines), 1, (argv, stderr))
        self.assertTrue(lines[0].startswith("error: "), (argv, stderr))
        self.assertNotIn("Traceback", stderr)


class BrokenSettingsFileCliTest(_CliEnvTest):
    def test_every_reader_fails_cleanly(self) -> None:
        for name, raw in _BROKEN_FILES.items():
            self.config.write_bytes(raw)
            for argv in self._commands():
                with self.subTest(case=name, command=argv[0]):
                    code, out, err = _run(argv)
                    self.assertOneLineError(argv, code, out, err)
                    self.assertTrue(
                        "settings file" in err or "geo_routing" in err, err
                    )

    def test_settings_path_is_a_directory(self) -> None:
        self.config.mkdir()
        for argv in self._commands():
            with self.subTest(command=argv[0]):
                code, out, err = _run(argv)
                self.assertOneLineError(argv, code, out, err)
                self.assertIn("directory", err)

    def test_write_never_overwrites_an_unparseable_file(self) -> None:
        for name, raw in _BROKEN_FILES.items():
            if name in {"string toggle", "integer toggle", "null toggle"}:
                continue  # valid JSON objects: a write replaces the bad value
            for value in ("on", "off"):
                with self.subTest(case=name, value=value):
                    self.config.write_bytes(raw)
                    argv = ["settings", "--config", str(self.config),
                            "--geo-routing", value]
                    code, out, err = _run(argv)
                    self.assertOneLineError(argv, code, out, err)
                    self.assertEqual(self.config.read_bytes(), raw)

    def test_write_repairs_a_wrong_typed_toggle(self) -> None:
        self.config.write_text('{"geo_routing": "on", "keep": 1}', encoding="utf-8")
        code, out, err = _run(
            ["settings", "--config", str(self.config), "--geo-routing", "off"]
        )
        self.assertEqual((code, err), (0, ""))
        self.assertIn("off", out)
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"geo_routing": False, "keep": 1})

    def test_process_flag_skips_a_broken_file_for_annotate_and_policy(self) -> None:
        # The documented precedence: a one-shot flag decides alone.
        self.config.write_bytes(_BROKEN_FILES["bad json"])
        for command, subject in (("annotate", "--ip"), ("policy", "--domain")):
            with self.subTest(command=command):
                code, out, err = _run([
                    command, "--config", str(self.config), "--no-geo-routing",
                    subject, "192.0.2.1" if subject == "--ip" else "example.com",
                ])
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.strip())


class BadEnvironmentCliTest(_CliEnvTest):
    def test_every_reader_fails_cleanly(self) -> None:
        self.config.write_text('{"geo_routing": false}', encoding="utf-8")
        for raw in _BAD_ENV:
            os.environ[ENV_GEO_ENABLED] = raw
            for argv in self._commands():
                with self.subTest(value=raw, command=argv[0]):
                    code, out, err = _run(argv)
                    self.assertOneLineError(argv, code, out, err)
                    self.assertIn(ENV_GEO_ENABLED, err)

    def test_failed_save_leaves_the_toggle_unchanged(self) -> None:
        os.environ[ENV_GEO_ENABLED] = "maybe"
        original = b'{"geo_routing": false}'
        for before in (original, None):
            for extra in ([], ["--json"]):
                with self.subTest(existing=before is not None, extra=extra):
                    if before is None:
                        self.config.unlink(missing_ok=True)
                    else:
                        self.config.write_bytes(before)
                    argv = ["settings", "--config", str(self.config),
                            "--geo-routing", "on", *extra]
                    code, out, err = _run(argv)
                    self.assertOneLineError(argv, code, out, err)
                    self.assertIn(ENV_GEO_ENABLED, err)
                    if before is None:
                        self.assertFalse(self.config.exists())
                    else:
                        self.assertEqual(self.config.read_bytes(), before)

    def test_blank_value_is_unset(self) -> None:
        for raw in ("", "   "):
            with self.subTest(value=raw):
                os.environ[ENV_GEO_ENABLED] = raw
                code, out, err = _run(["settings", "--config", str(self.config)])
                self.assertEqual((code, err), (0, ""))
                self.assertIn("default", out)


if __name__ == "__main__":
    unittest.main()
