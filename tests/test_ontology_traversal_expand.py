import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import expand
from tests.test_ontology_traversal import build


class ExpandInvariantTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_start_excluded_and_each_object_once(self):
        res = expand(self.r, self.ids["s1"], max_depth=4)
        found = [e["object"]["id"] for e in res]
        self.assertNotIn(self.ids["s1"], found)
        self.assertEqual(len(found), len(set(found)))

    def test_depths_within_limit_and_via_is_earlier(self):
        res = expand(self.r, self.ids["s1"], max_depth=2)
        self.assertTrue(res)
        reached = {self.ids["s1"]: 0}
        for e in res:
            self.assertTrue(1 <= e["depth"] <= 2)
            self.assertEqual(reached[e["via"]], e["depth"] - 1)
            reached[e["object"]["id"]] = e["depth"]

    def test_depth_zero_rejected(self):
        with self.assertRaises(OntologySchemaError):
            expand(self.r, self.ids["s1"], max_depth=0)


if __name__ == "__main__":
    unittest.main()
