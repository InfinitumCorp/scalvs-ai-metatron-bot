"""Settings screen and command output."""

from __future__ import annotations

import hashlib
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron.cli import main
from scalvs_metatron.geo_hook import clear_geo_cache
from scalvs_metatron.settings import ENV_GEO_ENABLED
from tests.dat_encode import sample_geoip, sample_geosite


def run(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {
            name: os.environ.get(name)
            for name in (
                ENV_GEO_ENABLED,
                "SCALVS_GEO_DATA_DIR",
                "SCALVS_GEO_LOCKFILE",
                "SCALVS_METATRON_ROOT",
                "SCALVS_METATRON_CONFIG",
            )
        }
        for name in self._saved:
            os.environ.pop(name, None)
        self.tmp = TemporaryDirectory()
        self.config = str(Path(self.tmp.name) / "settings.json")

    def test_settings_output_to_closed_pipe_exits_quietly(self) -> None:
        with mock.patch("builtins.print", side_effect=BrokenPipeError), \
                mock.patch("scalvs_metatron.cli._discard_stdout"):
            code = main(["settings", "--config", self.config])
        self.assertEqual(code, 1)

    def tearDown(self) -> None:
        self.tmp.cleanup()
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_path_outside_the_output_encoding_is_escaped(self) -> None:
        config = str(Path(self.tmp.name) / "\u914d\u7f6e.json")
        buffer = BytesIO()
        stdout = TextIOWrapper(buffer, encoding="ascii")
        with redirect_stdout(stdout):
            code = main(["settings", "--config", config])
        stdout.flush()
        self.assertEqual(code, 0)
        self.assertIn(b"\\u914d\\u7f6e.json", buffer.getvalue())

    def test_settings_default_and_persist(self) -> None:
        code, out, err = run(["settings", "--config", self.config])
        self.assertEqual(code, 0, err)
        self.assertIn("geo-routing: off", out)
        self.assertIn("effective: off", out)
        self.assertIn("source: default", out)
        code, out, err = run(["settings", "--config", self.config, "--geo-routing", "on"])
        self.assertEqual(code, 0, err)
        self.assertIn("geo-routing: on", out)
        self.assertIn("effective: on", out)
        self.assertIn("source: config", out)
        code, out, _err = run(["settings", "--config", self.config])
        self.assertEqual(code, 0)
        self.assertIn("geo-routing: on", out)

    def test_annotate_and_policy_match_when_off(self) -> None:
        code, out, err = run(
            ["annotate", "--config", self.config, "--ip", "192.0.2.1", "--domain", "mail.google.com"]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"ip": "192.0.2.1", "domain": "mail.google.com"})
        code, out, err = run(
            ["policy", "--config", self.config, "--ip", "192.0.2.1", "--domain", "mail.google.com"]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"route": "default"})

    def test_environment_off_keeps_the_default_output(self) -> None:
        run(["settings", "--config", self.config, "--geo-routing", "on"])
        os.environ[ENV_GEO_ENABLED] = "off"
        code, out, err = run(["policy", "--config", self.config, "--ip", "8.8.8.8"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"route": "default"})

    def test_on_without_datasets_does_not_pretend_to_be_off(self) -> None:
        empty = Path(self.tmp.name) / "empty-geo"
        empty.mkdir()
        os.environ["SCALVS_GEO_DATA_DIR"] = str(empty)
        os.environ["SCALVS_GEO_LOCKFILE"] = str(Path(self.tmp.name) / "missing.lock.json")
        code, out, err = run(
            ["policy", "--config", self.config, "--geo-routing", "--ip", "192.0.2.1"]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("lockfile", err)
        self.assertEqual(out, "")

    def _install_sample_datasets(self) -> Path:
        data = Path(self.tmp.name) / "geo"
        data.mkdir()
        geoip, geosite = sample_geoip(), sample_geosite()
        (data / "geoip.dat").write_bytes(geoip)
        (data / "geosite.dat").write_bytes(geosite)
        entries = []
        for repo, asset, save_as, payload in (
            ("geoip", "geoip.dat", "geoip.dat", geoip),
            ("domain-list-community", "dlc.dat", "geosite.dat", geosite),
        ):
            url = f"https://github.com/v2fly/{repo}/releases/download/t/{asset}"
            entries.append(
                {
                    "name": save_as,
                    "source": f"v2fly/{repo}",
                    "tag": "t",
                    "asset": asset,
                    "url": url,
                    "sha256_url": url + ".sha256sum",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "license": "test",
                    "save_as": save_as,
                }
            )
        lock = Path(self.tmp.name) / "geo.lock.json"
        lock.write_text(json.dumps({"datasets": entries}), encoding="utf-8")
        os.environ["SCALVS_GEO_DATA_DIR"] = str(data)
        os.environ["SCALVS_GEO_LOCKFILE"] = str(lock)
        clear_geo_cache()
        self.addCleanup(clear_geo_cache)
        return data

    def _batch_file(self, text: bytes) -> str:
        path = Path(self.tmp.name) / "records.jsonl"
        path.write_bytes(text)
        return str(path)

    def test_status_reports_ready_missing_and_mismatch(self) -> None:
        data = self._install_sample_datasets()
        code, out, err = run(["status", "--config", self.config])
        self.assertEqual(code, 0, err)
        self.assertIn("geo-routing: off (default)", out)
        self.assertIn("geoip.dat: ok", out)
        self.assertIn("ready: yes", out)
        (data / "geoip.dat").write_bytes(b"tampered")
        (data / "geosite.dat").unlink()
        code, out, _err = run(["status", "--config", self.config])
        self.assertEqual(code, 1)
        self.assertIn("geoip.dat: checksum mismatch", out)
        self.assertIn("geosite.dat: missing", out)
        self.assertIn("ready: no", out)

    def test_batch_annotates_each_line_and_reports_bad_ones(self) -> None:
        self._install_sample_datasets()
        source = self._batch_file(
            b'\xef\xbb\xbf{"id": 1, "ip": "10.1.2.3"}\n'
            b"\n"
            b"not json\n"
            b"[1]\n"
            b'{"id": 2, "ip": "nonsense"}\n'
            b"\xff\n"
            b'{"id": 3, "domain": "mail.google.com"}\r\n'
        )
        code, out, err = run(
            ["annotate", "--config", self.config, "--geo-routing", "--input", source]
        )
        self.assertEqual(code, 1)
        results = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([item["id"] for item in results], [1, 3])
        self.assertEqual(results[0]["geo"]["countries"], ["PRIVATE", "ZZ"])
        self.assertEqual(results[1]["geo"]["categories"], ["google"])
        for number in (3, 4, 5, 6):
            self.assertIn(f"line {number}:", err)

    def test_batch_off_passes_records_through_without_datasets(self) -> None:
        os.environ["SCALVS_GEO_LOCKFILE"] = str(Path(self.tmp.name) / "missing.json")
        source = self._batch_file(b'{"ip": "10.1.2.3"}\n{"ip": "10.1.2.4"}\n')
        code, out, err = run(["annotate", "--config", self.config, "--input", source])
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [json.loads(line) for line in out.splitlines()],
            [{"ip": "10.1.2.3"}, {"ip": "10.1.2.4"}],
        )
        code, out, err = run(["policy", "--config", self.config, "--input", source])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines(), ['{"route":"default"}'] * 2)

    def test_batch_reads_stdin(self) -> None:
        self._install_sample_datasets()
        stdin = mock.Mock(buffer=BytesIO(b'{"ip": "10.1.2.3"}\n'))
        with mock.patch("sys.stdin", stdin):
            code, out, err = run(
                ["policy", "--config", self.config, "--geo-routing", "--input", "-"]
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["geo"]["countries"], ["PRIVATE", "ZZ"])

    def test_batch_missing_input_file_is_an_error(self) -> None:
        source = str(Path(self.tmp.name) / "nope.jsonl")
        code, out, err = run(["annotate", "--config", self.config, "--input", source])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("nope.jsonl", err)

    def test_input_cannot_be_combined_with_a_single_subject(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            run(["annotate", "--input", "-", "--ip", "10.1.2.3"])
        self.assertEqual(caught.exception.code, 2)

    def test_fetch_reports_a_bad_lockfile_without_network(self) -> None:
        missing = str(Path(self.tmp.name) / "missing.lock.json")
        code, _out, err = run(["fetch", "--lock", missing, "--dest", self.tmp.name])
        self.assertEqual(code, 1)
        self.assertIn("lockfile not found", err)

    def test_invalid_environment_is_an_error(self) -> None:
        os.environ[ENV_GEO_ENABLED] = "maybe"
        code, _out, err = run(["settings", "--config", self.config])
        self.assertEqual(code, 1)
        self.assertIn(ENV_GEO_ENABLED, err)
