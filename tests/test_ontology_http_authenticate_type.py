import unittest

from scalvs_metatron.ontology_api import create_metatron_service, make_handler


class AuthenticateValidationTests(unittest.TestCase):
    def test_rejects_non_callable_authenticate(self):
        service = create_metatron_service()
        for bad in (None, "token", 5, {}, []):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    make_handler(service, bad)


if __name__ == "__main__":
    unittest.main()
