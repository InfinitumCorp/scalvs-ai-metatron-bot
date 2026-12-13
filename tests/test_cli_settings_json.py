"""`settings --json` prints the toggle as one JSON object."""

from __future__ import annotations

import json
import os
from contextlib import redirect_stdout
from io import BytesIO, TextIOWrapper
from pathlib import Path

from scalvs_metatron.cli import main
from scalvs_metatron.settings import ENV_GEO_ENABLED
from tests import test_cli
from tests.test_cli import run


# Import the module, not the class, so the loader does not collect CliTest here.
class SettingsJsonTest(test_cli.CliTest):
    def _settings(self, *extra: str) -> tuple[int, dict | None, str, str]:
        code, out, err = run(["settings", "--config", self.config, "--json", *extra])
        payload = json.loads(out) if out else None
        return code, payload, out, err

    def test_default_is_off(self) -> None:
        code, payload, out, err = self._settings()
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(out.count("\n"), 1, "one object on one line")
        self.assertEqual(
            payload,
            {
                "saved": False,
                "effective": False,
                "source": "default",
                "config": self.config,
            },
        )

    def test_persist_on_and_off(self) -> None:
        code, payload, _out, err = self._settings("--geo-routing", "on")
        self.assertEqual(code, 0, err)
        self.assertIs(payload["saved"], True)
        self.assertIs(payload["effective"], True)
        self.assertEqual(payload["source"], "config")
        _code, payload, _out, _err = self._settings()
        self.assertIs(payload["saved"], True)
        code, payload, _out, err = self._settings("--geo-routing", "off")
        self.assertEqual(code, 0, err)
        self.assertIs(payload["saved"], False)
        self.assertIs(payload["effective"], False)

    def test_environment_overrides_effective_only(self) -> None:
        self._settings("--geo-routing", "on")
        os.environ[ENV_GEO_ENABLED] = "off"
        _code, payload, _out, _err = self._settings()
        self.assertIs(payload["saved"], True)
        self.assertIs(payload["effective"], False)
        self.assertEqual(payload["source"], "environment")

    def test_matches_status_json_toggle(self) -> None:
        self._install_sample_datasets()
        self._settings("--geo-routing", "on")
        _code, settings_payload, _out, _err = self._settings()
        _code, out, _err = run(["status", "--config", self.config, "--json"])
        self.assertEqual(json.loads(out)["geo_routing"], settings_payload)

    def test_text_form_is_unchanged(self) -> None:
        code, out, err = run(["settings", "--config", self.config])
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("geo-routing: off\n"), out)
        self.assertRaises(json.JSONDecodeError, json.loads, out)

    def test_broken_settings_prints_no_json(self) -> None:
        Path(self.config).write_text("{not json", encoding="utf-8")
        code, payload, out, err = self._settings()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIsNone(payload)
        self.assertTrue(err.startswith("error:"), err)
        self.assertEqual(err.count("\n"), 1)
        self.assertNotIn("Traceback", err)

    def test_non_ascii_path_is_escaped_and_parses_back(self) -> None:
        config = str(Path(self.tmp.name) / "配置.json")
        buffer = BytesIO()
        stdout = TextIOWrapper(buffer, encoding="ascii")
        with redirect_stdout(stdout):
            code = main(["settings", "--config", config, "--json"])
        stdout.flush()
        self.assertEqual(code, 0)
        raw = buffer.getvalue()
        raw.decode("ascii")
        self.assertEqual(json.loads(raw)["config"], config)


# Keep only the tests defined here; the inherited ones run in test_cli.
for _name in [n for n in dir(test_cli.CliTest) if n.startswith("test_")]:
    if _name not in SettingsJsonTest.__dict__:
        setattr(SettingsJsonTest, _name, None)
del _name
