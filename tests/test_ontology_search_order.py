import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import search_objects


class SearchOrderTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_metatron_registry()
        schema = self.registry.schema.object_types
        self.type_name = schema[0].name if isinstance(schema, list) else next(iter(schema))

    def test_limit_is_prefix_of_full_result(self):
        full = search_objects(self.registry, self.type_name)
        for n in range(0, len(full) + 2):
            self.assertEqual(search_objects(self.registry, self.type_name, limit=n), full[:n])

    def test_repeated_search_is_stable(self):
        a = search_objects(self.registry, self.type_name)
        b = search_objects(self.registry, self.type_name)
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
