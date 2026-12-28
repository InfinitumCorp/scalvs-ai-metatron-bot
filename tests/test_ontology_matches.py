import unittest

from scalvs_metatron.ontology_metrics import matches


class MatchesTests(unittest.TestCase):
    def test_empty_where_matches_everything(self):
        self.assertTrue(matches({"a": 1}, {}))

    def test_bool_is_not_int(self):
        self.assertFalse(matches({"a": 1}, {"a": True}))
        self.assertFalse(matches({"a": True}, {"a": 1}))
        self.assertTrue(matches({"a": True}, {"a": True}))

    def test_missing_property_only_matches_none(self):
        self.assertFalse(matches({}, {"a": 0}))
        self.assertTrue(matches({}, {"a": None}))

    def test_all_entries_must_match(self):
        self.assertFalse(matches({"a": 1, "b": 2}, {"a": 1, "b": 3}))
        self.assertTrue(matches({"a": 1, "b": 2}, {"a": 1, "b": 2}))


if __name__ == "__main__":
    unittest.main()
