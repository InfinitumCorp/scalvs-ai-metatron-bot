"""Settings and lockfile readers report unparseable JSON as domain errors."""

import tempfile
import unittest
from pathlib import Path

from scalvs_metatron.geo_fetch import GeoFetchError, load_lock
from scalvs_metatron.settings import SettingsError, read_settings

_PAYLOADS = {
    "oversized integer": '{"a":' + "1" * 5000 + "}",
    "deep nesting": "[" * 200_000,
}


class PathologicalJsonTests(unittest.TestCase):
    def _check(self, reader, error):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for label, payload in _PAYLOADS.items():
                with self.subTest(label):
                    path.write_text(payload, encoding="utf-8")
                    with self.assertRaisesRegex(error, "not valid JSON"):
                        reader(path)

    def test_settings(self):
        self._check(read_settings, SettingsError)

    def test_lockfile(self):
        self._check(load_lock, GeoFetchError)


if __name__ == "__main__":
    unittest.main()
