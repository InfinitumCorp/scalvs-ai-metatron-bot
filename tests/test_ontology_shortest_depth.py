import unittest

from scalvs_metatron.ontology_traversal import shortest_path
from tests.test_ontology_traversal import build


class ShortestPathDepthTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_unreachable_within_depth_returns_none(self):
        self.assertIsNone(shortest_path(self.r, self.ids["u1"], self.ids["k1"], max_depth=2))

    def test_reachable_with_enough_depth(self):
        path = shortest_path(self.r, self.ids["u1"], self.ids["k1"], max_depth=4)
        self.assertIsNotNone(path)


if __name__ == "__main__":
    unittest.main()
