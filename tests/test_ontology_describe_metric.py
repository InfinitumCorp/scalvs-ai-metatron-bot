import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import describe_metric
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


if __name__ == "__main__":
    unittest.main()
