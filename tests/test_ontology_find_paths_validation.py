import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import MAX_PATHS, find_paths
from tests.test_ontology_traversal import build


class FindPathsValidationTests(unittest.TestCase):
    def test_same_source_and_target_is_single_empty_path(self):
        r, ids = build()
        self.assertEqual(find_paths(r, ids["s1"], ids["s1"]), [[]])

    def test_bad_limit_rejected(self):
        r, ids = build()
        for bad in (0, -1, True, "3", MAX_PATHS + 1, 1.5):
            with self.assertRaises(OntologySchemaError):
                find_paths(r, ids["s1"], ids["k1"], limit=bad)

    def test_unknown_endpoints_and_direction_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            find_paths(r, "missing", ids["k1"])
        with self.assertRaises(OntologySchemaError):
            find_paths(r, ids["s1"], "missing")
        with self.assertRaises(OntologySchemaError):
            find_paths(r, ids["s1"], ids["k1"], direction="up")

    def test_limit_one_returns_shortest_first(self):
        r, ids = build()
        allp = find_paths(r, ids["s1"], ids["k1"], max_depth=4)
        one = find_paths(r, ids["s1"], ids["k1"], max_depth=4, limit=1)
        self.assertEqual(len(one), 1)
        self.assertEqual(len(one[0]), min(len(p) for p in allp))


if __name__ == "__main__":
    unittest.main()
