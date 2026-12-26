import unittest

from scalvs_metatron.ontology_traversal import shortest_path
from tests.test_ontology_traversal import build


class ShortestPathSameNodeTests(unittest.TestCase):
    def test_same_node_result_is_stable(self):
        r, ids = build()
        a = shortest_path(r, ids["s1"], ids["s1"])
        b = shortest_path(r, ids["s1"], ids["s1"])
        self.assertEqual(a, b)
        self.assertEqual(a, [])


if __name__ == "__main__":
    unittest.main()
