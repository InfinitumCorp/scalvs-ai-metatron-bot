"""`status --json` gives the same report as the text form, as one JSON object."""

from __future__ import annotations

import json
import os
from io import BytesIO, TextIOWrapper
from contextlib import redirect_stdout
from pathlib import Path

from scalvs_metatron.cli import main
from scalvs_metatron.settings import ENV_GEO_ENABLED
from tests import test_cli
from tests.test_cli import run


# Import the module, not the class, so the loader does not collect CliTest here.
class StatusJsonTest(test_cli.CliTest):
    def _status(self, *extra: str) -> tuple[int, dict | None, str, str]:
        code, out, err = run(["status", "--config", self.config, "--json", *extra])
        payload = json.loads(out) if out else None
        return code, payload, out, err

    def test_ready_report(self) -> None:
        data = self._install_sample_datasets()
        code, payload, out, err = self._status()
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(out.count("\n"), 1, "one object on one line")
        self.assertIs(payload["ready"], True)
        self.assertEqual(
            payload["geo_routing"],
            {
                "saved": False,
                "effective": False,
                "source": "default",
                "config": self.config,
            },
        )
        self.assertEqual(payload["data_dir"], str(data))
        self.assertEqual(payload["lockfile"], os.environ["SCALVS_GEO_LOCKFILE"])
        self.assertEqual(
            payload["datasets"],
            [
                {"name": "geoip.dat", "tag": "t", "state": "ok"},
                {"name": "geosite.dat", "tag": "t", "state": "ok"},
            ],
        )

    def test_not_ready_exits_1_with_states(self) -> None:
        data = self._install_sample_datasets()
        (data / "geoip.dat").write_bytes(b"tampered")
        (data / "geosite.dat").unlink()
        code, payload, _out, err = self._status()
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        self.assertIs(payload["ready"], False)
        states = {item["name"]: item["state"] for item in payload["datasets"]}
        self.assertEqual(
            states, {"geoip.dat": "checksum mismatch", "geosite.dat": "missing"}
        )

    def test_matches_the_text_exit_code(self) -> None:
        data = self._install_sample_datasets()
        for mutate in (lambda: None, lambda: (data / "geoip.dat").unlink()):
            mutate()
            text_code, _out, _err = run(["status", "--config", self.config])
            json_code, _payload, _out, _err = self._status()
            self.assertEqual(text_code, json_code)

    def test_toggle_sources_are_reported(self) -> None:
        self._install_sample_datasets()
        run(["settings", "--config", self.config, "--geo-routing", "on"])
        _code, payload, _out, _err = self._status()
        self.assertEqual(payload["geo_routing"]["source"], "config")
        self.assertIs(payload["geo_routing"]["saved"], True)
        self.assertIs(payload["geo_routing"]["effective"], True)
        os.environ[ENV_GEO_ENABLED] = "off"
        _code, payload, _out, _err = self._status()
        self.assertIs(payload["geo_routing"]["saved"], True)
        self.assertIs(payload["geo_routing"]["effective"], False)
        self.assertEqual(payload["geo_routing"]["source"], "environment")

    def test_broken_settings_prints_no_json(self) -> None:
        self._install_sample_datasets()
        Path(self.config).write_text("{not json", encoding="utf-8")
        code, payload, out, err = self._status()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIsNone(payload)
        self.assertTrue(err.startswith("error:"), err)
        self.assertEqual(err.count("\n"), 1)
        self.assertNotIn("Traceback", err)

    def test_broken_lockfile_prints_no_json(self) -> None:
        self._install_sample_datasets()
        Path(os.environ["SCALVS_GEO_LOCKFILE"]).write_text("[]", encoding="utf-8")
        code, payload, out, err = self._status()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIsNone(payload)
        self.assertTrue(err.startswith("error:"), err)

    def test_non_ascii_path_is_escaped_and_parses_back(self) -> None:
        self._install_sample_datasets()
        config = str(Path(self.tmp.name) / "配置.json")
        buffer = BytesIO()
        stdout = TextIOWrapper(buffer, encoding="ascii")
        with redirect_stdout(stdout):
            main(["status", "--config", config, "--json"])
        stdout.flush()
        raw = buffer.getvalue()
        raw.decode("ascii")
        self.assertEqual(json.loads(raw)["geo_routing"]["config"], config)


# Keep only the tests defined here; the inherited ones run in test_cli.
for _name in [n for n in dir(test_cli.CliTest) if n.startswith("test_")]:
    if _name not in StatusJsonTest.__dict__:
        setattr(StatusJsonTest, _name, None)
del _name
