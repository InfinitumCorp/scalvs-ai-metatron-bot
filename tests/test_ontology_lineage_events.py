import unittest

from scalvs_metatron.ontology_lineage import LineageError
from tests.test_ontology_lineage import chain


class LineageEventTests(unittest.TestCase):
    def test_edge_update_records_event_and_changes_kind(self):
        g, a, t, x, c = chain()
        g.add_edge(x, c, "derives", actor="alice")
        self.assertEqual(g.edges[(x, c)]["kind"], "derives")
        last = g.events[-1]
        self.assertEqual(last["event"], "edge_updated")
        self.assertEqual(last["actor"], "alice")
        self.assertEqual(last["kind"], "derives")

    def test_identical_edge_is_idempotent_without_event(self):
        g, a, t, x, c = chain()
        count = len(g.events)
        created = g.edges[(x, c)]["created_at"]
        g.add_edge(x, c, "reads")
        self.assertEqual(len(g.events), count)
        self.assertEqual(g.edges[(x, c)]["created_at"], created)
        self.assertGreater(g.edges[(x, c)]["updated_at"], created)

    def test_invalid_edge_kind_rejected(self):
        g, a, t, x, c = chain()
        with self.assertRaises(LineageError):
            g.add_edge(a, x, "bogus")

    def test_transform_must_be_transform_node(self):
        g, a, t, x, c = chain()
        with self.assertRaises(LineageError):
            g.add_edge(a, x, "feeds", transform=c)
        self.assertNotIn((a, x), g.edges)


if __name__ == "__main__":
    unittest.main()
