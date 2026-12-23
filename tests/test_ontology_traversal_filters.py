import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class NeighbourFilterTests(unittest.TestCase):
    def test_object_type_filter_keeps_only_that_type(self):
        r, ids = build()
        rows = neighbours(r, ids["s1"], object_type="Message")
        self.assertTrue(rows)
        self.assertTrue(all(row["object"]["type"] == "Message" for row in rows))
        self.assertEqual(neighbours(r, ids["s1"], object_type="KnowledgeItem"), [])

    def test_unknown_object_type_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            neighbours(r, ids["s1"], object_type="Nope")

    def test_bad_link_types_rejected(self):
        r, ids = build()
        for bad in ("", ["ok", ""], [1], "no_such_link"):
            with self.subTest(bad=bad):
                with self.assertRaises(OntologySchemaError):
                    neighbours(r, ids["s1"], link_types=bad)

    def test_unknown_object_id_rejected(self):
        r, _ = build()
        for bad in ("missing", None, 5):
            with self.assertRaises(OntologySchemaError):
                neighbours(r, bad)


if __name__ == "__main__":
    unittest.main()
