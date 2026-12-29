import unittest

from scalvs_metatron.ontology_metrics import matches


class MatchesMissingKeyTests(unittest.TestCase):
    def test_empty_where_matches_everything(self):
        self.assertTrue(matches({"a": 1}, {}))
        self.assertTrue(matches({}, {}))

    def test_missing_key_never_matches_none(self):
        self.assertFalse(matches({}, {"a": 1}))

    def test_all_conditions_required(self):
        self.assertTrue(matches({"a": 1, "b": "x"}, {"a": 1, "b": "x"}))
        self.assertFalse(matches({"a": 1, "b": "y"}, {"a": 1, "b": "x"}))


if __name__ == "__main__":
    unittest.main()
