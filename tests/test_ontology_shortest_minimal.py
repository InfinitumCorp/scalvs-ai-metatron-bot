import unittest
from itertools import permutations

from scalvs_metatron.ontology_traversal import find_paths, shortest_path
from tests.test_ontology_traversal import build


class ShortestPathMinimalTests(unittest.TestCase):
    def test_shortest_is_no_longer_than_any_found_path(self):
        r, ids = build()
        for a, b in permutations(ids.values(), 2):
            best = shortest_path(r, a, b, max_depth=4)
            all_paths = find_paths(r, a, b, max_depth=4)
            if best is None:
                self.assertEqual(all_paths, [])
            else:
                self.assertLessEqual(len(best), min(len(p) for p in all_paths))


if __name__ == "__main__":
    unittest.main()
