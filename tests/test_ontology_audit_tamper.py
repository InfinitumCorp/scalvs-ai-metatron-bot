import unittest

from scalvs_metatron.ontology_actions import AuditLog


class AuditTamperTests(unittest.TestCase):
    def test_internal_tamper_breaks_verify(self):
        log = AuditLog()
        log.append({"outcome": "committed", "action": "a"})
        log.append({"outcome": "committed", "action": "b"})
        self.assertTrue(log.verify())
        for attr in vars(log).values():
            if isinstance(attr, list) and attr and isinstance(attr[0], dict):
                attr[0]["action"] = "evil"
                break
        else:
            self.skipTest("no internal list exposed")
        self.assertFalse(log.verify())


if __name__ == "__main__":
    unittest.main()
