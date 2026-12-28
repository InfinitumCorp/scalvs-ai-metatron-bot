import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import MAX_DEPTH, neighbours, shortest_path


class DepthCapTests(unittest.TestCase):
    def test_depth_above_cap_rejected(self):
        r = create_metatron_registry()
        with self.assertRaises(OntologySchemaError):
            shortest_path(r, "x", "y", max_depth=MAX_DEPTH + 1)

    def test_neighbours_bad_direction_rejected(self):
        r = create_metatron_registry()
        with self.assertRaises(OntologySchemaError):
            neighbours(r, "x", direction="sideways")


if __name__ == "__main__":
    unittest.main()
