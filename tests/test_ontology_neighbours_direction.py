import unittest

from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class NeighbourDirectionTests(unittest.TestCase):
    def test_in_and_out_partition_both(self):
        r, ids = build()
        both = neighbours(r, ids["s1"], direction="both")
        out = neighbours(r, ids["s1"], direction="out")
        inc = neighbours(r, ids["s1"], direction="in")
        key = lambda row: (row["link_type"], row["object"]["id"])
        self.assertEqual(sorted(map(key, both)), sorted(map(key, out + inc)))

    def test_bad_direction_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            neighbours(r, ids["s1"], direction="sideways")


if __name__ == "__main__":
    unittest.main()
