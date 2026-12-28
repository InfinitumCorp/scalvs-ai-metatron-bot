import unittest

from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class NeighbourObjectTypeTests(unittest.TestCase):
    def test_object_type_filter_keeps_only_that_type(self):
        r, ids = build()
        for oid in ids.values():
            allrows = neighbours(r, oid)
            for t in {row["object"]["type"] for row in allrows}:
                rows = neighbours(r, oid, object_type=t)
                self.assertEqual(
                    rows, [x for x in allrows if x["object"]["type"] == t]
                )
                self.assertTrue(all(x["object"]["type"] == t for x in rows))

    def test_unknown_object_type_rejected(self):
        r, ids = build()
        with self.assertRaises(Exception):
            neighbours(r, next(iter(ids.values())), object_type="NoSuchType")


if __name__ == "__main__":
    unittest.main()
