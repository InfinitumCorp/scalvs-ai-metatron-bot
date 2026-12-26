import unittest

from scalvs_metatron.ontology_traversal import shortest_path
from tests.test_ontology_traversal import build


class ShortestPathInvalidTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_invalid_direction_rejected(self):
        with self.assertRaises(Exception):
            shortest_path(self.r, self.ids["s1"], self.ids["k1"], direction="sideways")

    def test_negative_depth_rejected(self):
        with self.assertRaises(Exception):
            shortest_path(self.r, self.ids["s1"], self.ids["k1"], max_depth=-1)


if __name__ == "__main__":
    unittest.main()
