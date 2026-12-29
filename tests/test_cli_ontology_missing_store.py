import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import json

from tests.test_cli_ontology import ADMIN, run


class MissingStoreTests(unittest.TestCase):
    def test_missing_store_starts_clean_without_traceback(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp) / "absent.json"
            code, out, err = run([json.dumps({"principal": ADMIN, "method": "GET", "path": "/ontology/schema"})], "--store", str(store))
        self.assertNotIn("Traceback", err)
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 1)


if __name__ == "__main__":
    unittest.main()
