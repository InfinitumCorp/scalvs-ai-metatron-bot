import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import MAX_DEPTH, find_paths
from tests.test_ontology_traversal import build


class FindPathsDepthTests(unittest.TestCase):
    def test_paths_never_exceed_max_depth(self):
        r, ids = build()
        for d in (1, 2, 3):
            for p in find_paths(r, ids["s1"], ids["k1"], max_depth=d):
                self.assertLessEqual(len(p), d)

    def test_depth_out_of_range_rejected(self):
        r, ids = build()
        for bad in (0, MAX_DEPTH + 1, True):
            with self.assertRaises(OntologySchemaError):
                find_paths(r, ids["s1"], ids["k1"], max_depth=bad)


if __name__ == "__main__":
    unittest.main()
