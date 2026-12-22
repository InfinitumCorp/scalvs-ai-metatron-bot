import re
import unittest
from pathlib import Path

from scalvs_metatron.ontology_api import ROUTES

DOC = Path(__file__).resolve().parent.parent / "docs" / "ONTOLOGY.md"


class OntologyDocsRoutesTest(unittest.TestCase):
    def test_every_route_is_documented(self):
        text = DOC.read_text(encoding="utf-8")
        for method, pattern, _ in ROUTES:
            prefix = re.split(r"\(\?P", pattern)[0].rstrip("/")
            self.assertIn(f"| {method} | `{prefix}", text, f"{method} {pattern} undocumented")


if __name__ == "__main__":
    unittest.main()
