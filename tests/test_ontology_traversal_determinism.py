import unittest

from scalvs_metatron.ontology_traversal import find_paths, shortest_path
from tests.test_ontology_traversal import build


class DeterminismTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_find_paths_is_repeatable(self):
        a = find_paths(self.r, self.ids["u1"], self.ids["k1"], max_depth=6)
        b = find_paths(self.r, self.ids["u1"], self.ids["k1"], max_depth=6)
        self.assertEqual(a, b)
        self.assertTrue(a)

    def test_shortest_path_is_first_of_find_paths(self):
        paths = find_paths(self.r, self.ids["u1"], self.ids["k1"], max_depth=6)
        self.assertEqual(shortest_path(self.r, self.ids["u1"], self.ids["k1"], max_depth=6), paths[0])
        self.assertEqual(min(len(p) for p in paths), len(paths[0]))

    def test_out_only_direction_cannot_reach_upstream(self):
        self.assertIsNone(shortest_path(self.r, self.ids["k1"], self.ids["m1"], direction="out"))
        self.assertIsNotNone(shortest_path(self.r, self.ids["m1"], self.ids["k1"], direction="out"))


if __name__ == "__main__":
    unittest.main()
