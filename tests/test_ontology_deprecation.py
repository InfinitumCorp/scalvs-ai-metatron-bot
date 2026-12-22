import unittest

from scalvs_metatron.ontology_schema import (
    ObjectType,
    OntologySchema,
    OntologySchemaError,
    PropertyDef,
)


def _schema():
    s = OntologySchema()
    s.register_object_type(
        ObjectType(name="User", primary_key="user_id", properties=(PropertyDef("user_id", "string", required=True),))
    )
    return s


class DeprecationTests(unittest.TestCase):
    def test_deprecate_is_idempotent(self):
        s = _schema()
        first = s.deprecate_object_type("User")
        again = s.deprecate_object_type("User")
        self.assertEqual(first.version, again.version)
        self.assertTrue(again.deprecated)

    def test_deprecate_unknown_type_raises(self):
        with self.assertRaisesRegex(OntologySchemaError, "unknown object type"):
            _schema().deprecate_object_type("Nope")


if __name__ == "__main__":
    unittest.main()
