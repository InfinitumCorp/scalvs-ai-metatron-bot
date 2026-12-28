import json
import unittest

from scalvs_metatron.ontology_metrics import evaluate_metric
from tests.test_ontology_metrics import seeded


class GroupOrderTests(unittest.TestCase):
    def test_group_rows_sorted_and_stable(self):
        registry = seeded()
        rows = evaluate_metric(registry, "session_count", group_by="channel")
        channels = [r["group"]["channel"] for r in rows]
        non_null = [c for c in channels if c is not None]
        self.assertEqual(non_null, sorted(non_null, key=lambda v: json.dumps(v)))
        if None in channels:
            self.assertIsNone(channels[-1])
        self.assertEqual(rows, evaluate_metric(registry, "session_count", group_by="channel"))


if __name__ == "__main__":
    unittest.main()
