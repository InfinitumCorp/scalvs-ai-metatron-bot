import unittest

from scalvs_metatron.ontology_api import create_metatron_service, make_handler


class MaxBodyValidationTests(unittest.TestCase):
    def setUp(self):
        self.service = create_metatron_service()

    def test_rejects_non_positive_and_non_int_max_body(self):
        for bad in (True, False, -5, 0, "512", 1.5, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    make_handler(self.service, lambda h: None, max_body=bad)

    def test_accepts_positive_int(self):
        self.assertTrue(make_handler(self.service, lambda h: None, max_body=1))


if __name__ == "__main__":
    unittest.main()
