import unittest

from scalvs_metatron.ontology_traversal import MAX_DEPTH


class MaxDepthConst(unittest.TestCase):
    def test_positive_int(self):
        self.assertIsInstance(MAX_DEPTH, int)
        self.assertGreater(MAX_DEPTH, 0)


if __name__ == "__main__":
    unittest.main()
