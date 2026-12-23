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


if __name__ == "__main__":
    unittest.main()
