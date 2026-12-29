import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.test_cli_ontology import run


class CorruptStoreTests(unittest.TestCase):
    def test_corrupt_store_is_clean_nonzero_error(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp) / "s.json"
            store.write_text("{bad", encoding="utf-8")
            code, out, err = run(['{"route":"GET /ontology/schema"}'], "--store", str(store))
        self.assertNotEqual(code, 0)
        self.assertEqual(out, [])
        self.assertIn("not valid JSON", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
