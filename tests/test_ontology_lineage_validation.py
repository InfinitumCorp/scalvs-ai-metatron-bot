import unittest

from scalvs_metatron.ontology_lineage import LineageError, MAX_DEPTH
from tests.test_ontology_lineage import chain


class LineageValidation(unittest.TestCase):
    def test_cycle_rejected(self):
        g, a, t, x, c = chain()
        up, down = next(iter(g.edges))
        with self.assertRaises(LineageError):
            g.add_edge(down, up)

    def test_bad_edge_kind_rejected(self):
        g, a, t, x, c = chain()
        up, down = next(iter(g.edges))
        with self.assertRaises(LineageError):
            g.add_edge(up, down, kind="bogus")

    def test_bad_max_depth_rejected(self):
        g, a, t, x, c = chain()
        for bad in (0, -1, MAX_DEPTH + 1, True, "2"):
            with self.assertRaises(LineageError):
                g.downstream(a, bad)
            with self.assertRaises(LineageError):
                g.upstream(a, bad)

    def test_unknown_node_rejected(self):
        g, a, t, x, c = chain()
        with self.assertRaises(LineageError):
            g.impact_analysis("nope:missing")
