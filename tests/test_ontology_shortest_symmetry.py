import unittest

from scalvs_metatron.ontology_traversal import shortest_path
from tests.test_ontology_traversal import build


class ShortestPathSymmetryTests(unittest.TestCase):
    def test_both_direction_length_is_symmetric(self):
        r, ids = build()
        forward = shortest_path(r, ids["u1"], ids["k1"], max_depth=6)
        backward = shortest_path(r, ids["k1"], ids["u1"], max_depth=6)
        self.assertIsNotNone(forward)
        self.assertIsNotNone(backward)
        self.assertEqual(len(forward), len(backward))

    def test_same_object_gives_empty_path(self):
        r, ids = build()
        self.assertEqual(shortest_path(r, ids["u1"], ids["u1"]), [])


if __name__ == "__main__":
    unittest.main()
