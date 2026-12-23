import unittest

from scalvs_metatron.ontology_actions import AuditLog


class AuditFilterTests(unittest.TestCase):
    def test_multi_key_filter_and_strict_equality(self):
        log = AuditLog()
        log.append({"outcome": "committed", "action": "a", "n": 1})
        log.append({"outcome": "committed", "action": "b", "n": True})
        log.append({"outcome": "denied", "action": "a", "n": 1})
        self.assertEqual(len(log.entries(outcome="committed", action="a")), 1)
        self.assertEqual(len(log.entries(action="a")), 2)
        self.assertEqual(len(log.entries(missing="x")), 0)
        self.assertEqual(len(log.entries(n=1)), 2)  # True is not 1
        self.assertEqual(len(log.entries()), 3)
        self.assertTrue(log.verify())


if __name__ == "__main__":
    unittest.main()
