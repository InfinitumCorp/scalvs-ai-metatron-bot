import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import expand
from tests.test_ontology_traversal import build


class ExpandTests(unittest.TestCase):
    def test_depth_one_is_subset_of_depth_three(self):
        r, ids = build()
        d1 = {x["object"]["id"] for x in expand(r, ids["s1"], max_depth=1)}
        d3 = {x["object"]["id"] for x in expand(r, ids["s1"], max_depth=3)}
        self.assertTrue(d1 <= d3)

    def test_start_excluded_and_unique_with_min_depth(self):
        r, ids = build()
        rows = expand(r, ids["s1"], max_depth=4)
        got = [x["object"]["id"] for x in rows]
        self.assertNotIn(ids["s1"], got)
        self.assertEqual(len(got), len(set(got)))
        self.assertTrue(all(x["depth"] >= 1 for x in rows))

    def test_depth_zero_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            expand(r, ids["s1"], max_depth=0)

    def test_bad_inputs_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            expand(r, "missing")
        with self.assertRaises(OntologySchemaError):
            expand(r, ids["s1"], direction="sideways")


if __name__ == "__main__":
    unittest.main()
