"""unittest mirror of tests/test_persistence.py so it runs without pytest."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scalvs_metatron.persistence import OntologyPersistence, OntologyPersistenceError


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)

    def test_roundtrip_and_missing(self):
        p = OntologyPersistence(self.tmp / "o.json")
        self.assertEqual(p.load(), {})
        p.save({"a": 1})
        self.assertEqual(p.load(), {"a": 1})

    def test_invalid_utf8(self):
        f = self.tmp / "o.json"
        f.write_bytes(b'{"a": "\xff\xfe"}')
        with self.assertRaisesRegex(OntologyPersistenceError, "UTF-8"):
            OntologyPersistence(f).load()

    def test_deeply_nested(self):
        f = self.tmp / "o.json"
        f.write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
        with self.assertRaises(OntologyPersistenceError):
            OntologyPersistence(f).load()

    def test_non_object_rejected(self):
        f = self.tmp / "o.json"
        f.write_text(json.dumps([1]), encoding="utf-8")
        with self.assertRaisesRegex(OntologyPersistenceError, "object"):
            OntologyPersistence(f).load()

    def test_failed_serialization_keeps_previous_file(self):
        f = self.tmp / "o.json"
        p = OntologyPersistence(f)
        p.save({"a": 1})
        with self.assertRaises(ValueError):
            p.save({"a": float("nan")})
        self.assertEqual(p.load(), {"a": 1})
        self.assertEqual([x.name for x in self.tmp.iterdir()], ["o.json"])

    def test_failed_replace_cleans_up_temp(self):
        f = self.tmp / "o.json"
        p = OntologyPersistence(f)
        p.save({"a": 1})
        with mock.patch("scalvs_metatron.persistence.os.replace", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                p.save({"a": 2})
        self.assertEqual(p.load(), {"a": 1})
        self.assertEqual([x.name for x in self.tmp.iterdir()], ["o.json"])

    def test_creates_parent_dirs(self):
        p = OntologyPersistence(self.tmp / "x" / "y" / "o.json")
        p.save({"k": "v"})
        self.assertEqual(p.load(), {"k": "v"})

    @unittest.skipIf(sys.platform == "win32", "no directory fsync on Windows")
    def test_fsync_parent_after_replace(self):
        events = []
        real_replace, real_fsync = os.replace, os.fsync
        with mock.patch("scalvs_metatron.persistence.os.replace",
                        lambda a, b: (events.append("replace"), real_replace(a, b))[1]), \
             mock.patch("scalvs_metatron.persistence.os.fsync",
                        lambda fd: (events.append("fsync"), real_fsync(fd))[1]):
            OntologyPersistence(self.tmp / "o.json").save({"a": 1})
        self.assertEqual(events, ["fsync", "replace", "fsync"])

    def test_non_finite_rejected_on_load(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(literal=literal):
                path = self.tmp / "n.json"
                path.write_text('{"a": %s}' % literal, encoding="utf-8")
                with self.assertRaisesRegex(OntologyPersistenceError, "not valid JSON"):
                    OntologyPersistence(path).load()


if __name__ == "__main__":
    unittest.main()
