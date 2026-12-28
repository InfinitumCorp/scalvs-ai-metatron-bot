import unittest

from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class NeighbourDirectionTests(unittest.TestCase):
    def test_out_and_in_partition_both(self):
        r, _ids = build()
        for obj_id in list(r.objects):
            both = neighbours(r, obj_id, direction="both")
            out = neighbours(r, obj_id, direction="out")
            inn = neighbours(r, obj_id, direction="in")
            key = lambda row: (row["link_type"], row["direction"], row["object"]["id"])
            self.assertEqual(sorted(map(key, both)), sorted(map(key, out + inn)))
            self.assertTrue(all(x["direction"] == "out" for x in out))
            self.assertTrue(all(x["direction"] == "in" for x in inn))


if __name__ == "__main__":
    unittest.main()
