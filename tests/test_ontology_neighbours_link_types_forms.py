import unittest

from scalvs_metatron.ontology_traversal import neighbours
from tests.test_ontology_traversal import build


class LinkTypesFormsTests(unittest.TestCase):
    def test_str_list_tuple_generator_equivalent(self):
        r, ids = build()
        every = neighbours(r, ids["s1"])
        name = every[0]["link_type"]
        expected = [row for row in every if row["link_type"] == name]
        self.assertEqual(neighbours(r, ids["s1"], link_types=name), expected)
        self.assertEqual(neighbours(r, ids["s1"], link_types=[name]), expected)
        self.assertEqual(neighbours(r, ids["s1"], link_types=(name,)), expected)
        self.assertEqual(neighbours(r, ids["s1"], link_types=(n for n in [name])), expected)
        self.assertEqual(neighbours(r, ids["s1"], link_types=[name, name]), expected)


if __name__ == "__main__":
    unittest.main()
