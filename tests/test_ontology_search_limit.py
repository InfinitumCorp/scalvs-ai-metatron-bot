import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import matches, search_objects
from scalvs_metatron.ontology_schema import OntologySchemaError


class SearchLimitTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_metatron_registry()
        self.type_name = self.registry.schema.object_types[0].name if isinstance(
            self.registry.schema.object_types, list
        ) else next(iter(self.registry.schema.object_types))

    def test_invalid_limits_rejected(self):
        for bad in (-1, True, 1.5, "3"):
            with self.assertRaises(OntologySchemaError, msg=repr(bad)):
                search_objects(self.registry, self.type_name, limit=bad)

    def test_zero_limit_returns_empty(self):
        self.assertEqual(search_objects(self.registry, self.type_name, limit=0), [])

    def test_unknown_type_rejected(self):
        with self.assertRaises(Exception):
            search_objects(self.registry, "NoSuchType")

    def test_where_must_be_object(self):
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, self.type_name, where=["x"])

    def test_bool_and_int_never_equal(self):
        self.assertFalse(matches({"a": 1}, {"a": True}))
        self.assertFalse(matches({"a": True}, {"a": 1}))
        self.assertTrue(matches({"a": True}, {"a": True}))
        self.assertFalse(matches({}, {"a": 0}))


if __name__ == "__main__":
    unittest.main()
