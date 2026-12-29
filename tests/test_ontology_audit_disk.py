import tempfile
import unittest
from pathlib import Path

from scalvs_metatron.ontology_actions import AuditLog


class AuditDiskTamperTests(unittest.TestCase):
    def _log(self, tmp):
        log = AuditLog(Path(tmp) / "audit.jsonl")
        for name in ("a", "b", "c"):
            log.append({"outcome": "committed", "action": name})
        return log

    def test_truncating_file_breaks_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self._log(tmp)
            self.assertTrue(log.verify())
            lines = log.path.read_text(encoding="utf-8").splitlines()
            log.path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            self.assertFalse(log.verify())

    def test_editing_file_breaks_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self._log(tmp)
            text = log.path.read_text(encoding="utf-8").replace('"a"', '"z"', 1)
            log.path.write_text(text, encoding="utf-8")
            self.assertFalse(log.verify())

    def test_deleting_file_breaks_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self._log(tmp)
            log.path.unlink()
            self.assertFalse(log.verify())


if __name__ == "__main__":
    unittest.main()
