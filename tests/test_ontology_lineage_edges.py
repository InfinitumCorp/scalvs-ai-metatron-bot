import unittest

from scalvs_metatron.ontology_lineage import LineageError
from tests.test_ontology_lineage import chain


class LineageEdgeEdgeCases(unittest.TestCase):
    def test_remove_edge_then_missing_raises(self):
        g, a, t, x, c = chain()
        edges = list(g.edges)
        up, down = edges[0]
        g.remove_edge(up, down, actor="tester")
        self.assertNotIn((up, down), g.edges)
        with self.assertRaises(LineageError):
            g.remove_edge(up, down)

    def test_self_edge_rejected(self):
        g, a, t, x, c = chain()
        nid = a
        with self.assertRaises(LineageError):
            g.add_edge(nid, nid)

    def test_impact_shrinks_after_edge_removed(self):
        g, a, t, x, c = chain()
        before = g.impact_analysis(a)["affected_count"]
        up, down = next(iter(g.edges))
        g.remove_edge(up, down, actor="tester")
        after = g.impact_analysis(a)["affected_count"]
        self.assertLessEqual(after, before)
        self.assertEqual(g.impact_analysis(a)["node"], a)


if __name__ == "__main__":
    unittest.main()
