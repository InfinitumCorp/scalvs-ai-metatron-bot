import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import evaluate_metric
from scalvs_metatron.ontology_schema import OntologySchemaError


class GroupByErrorTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_metatron_registry()
        metric = next(iter(self.registry.schema.metrics))
        self.metric = metric

    def test_empty_group_by_list_rejected(self):
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, self.metric, group_by=[])

    def test_unknown_group_by_property_rejected(self):
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, self.metric, group_by="no_such_prop")

    def test_non_string_group_by_key_rejected(self):
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, self.metric, group_by=[1])

    def test_unknown_metric_rejected(self):
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, "no_such_metric")


if __name__ == "__main__":
    unittest.main()
