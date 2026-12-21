import unittest

from scalvs_metatron.ontology_actions import AuditLog


class AuditCopyTests(unittest.TestCase):
    def test_entries_are_copies_and_cannot_tamper(self):
        log = AuditLog()
        returned = log.append({"outcome": "committed", "action": "x", "detail": {"a": 1}})
        returned["detail"]["a"] = 2
        returned["outcome"] = "denied"
        listed = log.entries()
        listed[0]["detail"]["a"] = 3
        self.assertEqual(log.entries()[0]["detail"]["a"], 1)
        self.assertEqual(log.entries(outcome="committed")[0]["action"], "x")
        self.assertEqual(log.entries(outcome="denied"), [])
        self.assertTrue(log.verify())


if __name__ == "__main__":
    unittest.main()
