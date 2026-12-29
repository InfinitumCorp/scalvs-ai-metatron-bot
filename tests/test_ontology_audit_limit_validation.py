import unittest

from scalvs_metatron.ontology_api import create_metatron_service
from scalvs_metatron.ontology_actions import Principal

ADMIN = Principal("ops", ("admin",))


class AuditLimitValidationTests(unittest.TestCase):
    def setUp(self):
        self.service = create_metatron_service()

    def test_bad_limits_are_rejected_with_400(self):
        for bad in ("abc", "-1", "0", "1001", "1.5"):
            with self.subTest(limit=bad):
                status, body = self.service.handle(ADMIN, "GET", "/ontology/audit", query={"limit": bad})
                self.assertEqual(status, 400)
                self.assertFalse(body.get("ok", False))

    def test_boundary_limits_are_accepted(self):
        for good in ("1", "1000"):
            with self.subTest(limit=good):
                status, body = self.service.handle(ADMIN, "GET", "/ontology/audit", query={"limit": good})
                self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
