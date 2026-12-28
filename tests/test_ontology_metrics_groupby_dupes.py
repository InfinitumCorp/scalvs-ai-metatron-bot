import unittest

from scalvs_metatron.ontology_metrics import evaluate_metric
from tests.test_ontology_metrics import seeded


class GroupByDuplicateKeyTests(unittest.TestCase):
    def test_duplicate_group_keys_match_single_key_totals(self):
        registry = seeded()
        single = evaluate_metric(registry, "session_count", group_by="channel")
        dupes = evaluate_metric(registry, "session_count", group_by=["channel", "channel"])
        self.assertEqual(
            {r["group"]["channel"]: r["value"] for r in single},
            {r["group"]["channel"]: r["value"] for r in dupes},
        )

    def test_group_by_tuple_accepted(self):
        registry = seeded()
        rows = evaluate_metric(registry, "session_count", group_by=("channel", "status"))
        self.assertEqual(sum(r["value"] for r in rows), 5)


if __name__ == "__main__":
    unittest.main()
