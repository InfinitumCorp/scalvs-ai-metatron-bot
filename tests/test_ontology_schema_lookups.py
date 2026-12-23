import unittest

from scalvs_metatron.ontology_schema import (
    LinkType,
    ObjectType,
    OntologySchema,
    OntologySchemaError,
    PropertyDef,
)


def _user():
    return ObjectType(name="User", primary_key="user_id", properties=(PropertyDef("user_id", "string", required=True),))


class SchemaLookupTests(unittest.TestCase):
    def test_unknown_link_type_raises(self):
        with self.assertRaisesRegex(OntologySchemaError, "unknown link type"):
            OntologySchema().require_link_type("nope")

    def test_unknown_metric_raises(self):
        with self.assertRaisesRegex(OntologySchemaError, "unknown metric"):
            OntologySchema().require_metric("nope")

    def test_link_with_unknown_endpoint_refused(self):
        s = OntologySchema()
        s.register_object_type(_user())
        with self.assertRaisesRegex(OntologySchemaError, "unknown object type"):
            s.register_link_type(LinkType(name="owns", source_type="User", target_type="Ghost"))


if __name__ == "__main__":
    unittest.main()
