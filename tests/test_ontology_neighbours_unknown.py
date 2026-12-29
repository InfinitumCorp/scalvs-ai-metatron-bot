import unittest

from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class UnknownInputNeighbourTests(unittest.TestCase):
    def test_unknown_object_rejected(self):
        r, _ = build()
        with self.assertRaises(Exception):
            neighbours(r, "no-such-object")

    def test_unknown_object_type_filter_rejected(self):
        r, ids = build()
        first = next(iter(ids.values()))
        with self.assertRaises(Exception):
            neighbours(r, first, object_type="NotAType")

    def test_unknown_link_type_rejected(self):
        r, ids = build()
        first = next(iter(ids.values()))
        with self.assertRaises(Exception):
            neighbours(r, first, link_types="not_a_link")


if __name__ == "__main__":
    unittest.main()
