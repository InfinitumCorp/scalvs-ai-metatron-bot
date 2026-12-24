import unittest

from scalvs_metatron.ontology_traversal import shortest_path
from tests.test_ontology_traversal import build


class ShortestPathDirectionTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_outgoing_only_follows_link_direction(self):
        # s1 -> m1 -> t1 -> k1 exists in the outgoing direction.
        self.assertIsNotNone(shortest_path(self.r, self.ids["s1"], self.ids["k1"], direction="out"))

    def test_outgoing_only_cannot_go_against_links(self):
        # k1 has no outgoing links, so s1 is unreachable from it going "out".
        self.assertIsNone(shortest_path(self.r, self.ids["k1"], self.ids["s1"], direction="out"))

    def test_incoming_reaches_source_of_links(self):
        self.assertIsNotNone(shortest_path(self.r, self.ids["k1"], self.ids["s1"], direction="in"))


if __name__ == "__main__":
    unittest.main()
