import unittest

from scalvs_metatron.ontology_traversal import shortest_path
from tests.test_ontology_traversal import build


class ShortestPathFilterTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_unknown_link_type_rejected(self):
        with self.assertRaises(Exception):
            shortest_path(self.r, self.ids["u1"], self.ids["k1"], link_types=["nope"])

    def test_unknown_source_rejected(self):
        with self.assertRaises(Exception):
            shortest_path(self.r, "missing", self.ids["k1"])

    def test_bad_direction_rejected(self):
        with self.assertRaises(Exception):
            shortest_path(self.r, self.ids["u1"], self.ids["k1"], direction="sideways")


if __name__ == "__main__":
    unittest.main()
