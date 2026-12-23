import json
import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import describe_metric, evaluate_metric
from scalvs_metatron.ontology_schema import OntologySchemaError


class DescribeMetricTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_metatron_registry()

    def test_describes_every_seeded_metric(self):
        for name in self.registry.schema.metrics:
            info = describe_metric(self.registry, name)
            self.assertEqual(info["name"], name)
            self.assertIn("aggregation", info)

    def test_unknown_metric_rejected(self):
        with self.assertRaises(OntologySchemaError):
            describe_metric(self.registry, "no_such_metric")

    def test_description_is_json_serializable(self):
        for name in self.registry.schema.metrics:
            json.dumps(describe_metric(self.registry, name))

    def test_ratio_metric_on_empty_registry_is_none(self):
        self.assertIsNone(evaluate_metric(self.registry, "resolution_rate"))


if __name__ == "__main__":
    unittest.main()
