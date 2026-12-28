import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import MAX_PATHS, find_paths
from tests.test_ontology_traversal import build


class FindPathsLimitBoundsTests(unittest.TestCase):
    def test_limit_bounds_enforced(self):
        r, ids = build()
        for bad in (0, -1, MAX_PATHS + 1, True, "3", 1.5):
            with self.assertRaises(OntologySchemaError):
                find_paths(r, ids["s1"], ids["s1"], limit=bad)
        self.assertEqual(find_paths(r, ids["s1"], ids["s1"], limit=MAX_PATHS), [[]])

    def test_paths_sorted_shortest_first(self):
        r, ids = build()
        keys = [k for k in ids if k != "s1"]
        for k in keys:
            lens = [len(p) for p in find_paths(r, ids["s1"], ids[k], max_depth=4)]
            self.assertEqual(lens, sorted(lens))


if __name__ == "__main__":
    unittest.main()
