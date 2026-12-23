import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import evaluate_metric
from scalvs_metatron.ontology_schema import OntologySchemaError


class EmptyAndWhereTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_metatron_registry()
        self.metric = next(iter(self.registry.schema.metrics))

    def test_group_by_on_empty_registry_returns_no_rows(self):
        prop = self.registry.schema.require_object_type(
            self.registry.schema.require_metric(self.metric).object_type
        ).properties[0].name
        self.assertEqual(evaluate_metric(self.registry, self.metric, group_by=prop), [])

    def test_unknown_where_property_rejected(self):
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, self.metric, where={"no_such_prop": 1})


if __name__ == "__main__":
    unittest.main()
