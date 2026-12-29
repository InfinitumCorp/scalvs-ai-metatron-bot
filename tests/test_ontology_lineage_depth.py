import unittest

from scalvs_metatron.ontology_lineage import MAX_DEPTH, LineageError
from tests.test_ontology_lineage import chain


class LineageDepthTests(unittest.TestCase):
    def test_upstream_depth_limits_and_paths(self):
        g, a, t, x, c = chain()
        self.assertEqual([n["id"] for n in g.upstream(c, max_depth=1)], [x])
        full = g.upstream(c)
        self.assertEqual([n["depth"] for n in full], [1, 2, 3])
        self.assertEqual(full[-1]["path"], [c, x, t, a])

    def test_impact_depth_limits_affected(self):
        g, a, t, x, c = chain()
        self.assertEqual(g.impact_analysis(a, max_depth=2)["affected_count"], 2)
        self.assertEqual(g.impact_analysis(a)["affected_count"], 3)

    def test_invalid_depths_rejected(self):
        g, a, *_ = chain()
        for bad in (0, -1, MAX_DEPTH + 1, True, "2", 1.5):
            with self.assertRaises(LineageError):
                g.downstream(a, max_depth=bad)
            with self.assertRaises(LineageError):
                g.upstream(a, max_depth=bad)


if __name__ == "__main__":
    unittest.main()
