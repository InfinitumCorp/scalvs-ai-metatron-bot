import unittest

from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class IsolatedNeighbourTests(unittest.TestCase):
    def test_object_without_links_has_no_neighbours(self):
        r, ids = build()
        ids["iso"] = r.register_object("KnowledgeItem", {"item_id": "iso", "title": "Lonely"})
        for direction in ("in", "out", "both"):
            self.assertEqual(neighbours(r, ids["iso"], direction=direction), [])


if __name__ == "__main__":
    unittest.main()
