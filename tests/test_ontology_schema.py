import json
import tempfile
import unittest
from pathlib import Path

from scalvs_metatron.ontology import OntologyRegistry
from scalvs_metatron.ontology_schema import (
    LinkType,
    MetricDefinition,
    ObjectType,
    OntologySchema,
    OntologySchemaError,
    PropertyDef,
)
from scalvs_metatron.persistence import OntologyPersistence, OntologyPersistenceError


def user_type(**extra):
    return ObjectType(
        name="User",
        primary_key="user_id",
        properties=(
            PropertyDef("user_id", "string", required=True),
            PropertyDef("handle", "string"),
        ),
        **extra,
    )


def session_type():
    return ObjectType(
        name="BotSession",
        primary_key="session_id",
        properties=(
            PropertyDef("session_id", "string", required=True),
            PropertyDef("status", "string", required=True),
            PropertyDef("turns", "integer"),
            PropertyDef("handed_off", "boolean"),
        ),
        tags=("conversation",),
    )


def make_schema():
    schema = OntologySchema()
    schema.register_object_type(user_type())
    schema.register_object_type(session_type())
    schema.register_link_type(LinkType("belongs_to", "BotSession", "User", "many_to_one"))
    return schema


class ObjectTypeValidationTest(unittest.TestCase):
    def test_primary_key_must_be_a_required_property(self):
        schema = OntologySchema()
        with self.assertRaisesRegex(OntologySchemaError, "primary key"):
            schema.register_object_type(
                ObjectType("X", "missing", (PropertyDef("a", "string", required=True),))
            )
        with self.assertRaisesRegex(OntologySchemaError, "must be required"):
            schema.register_object_type(ObjectType("X", "a", (PropertyDef("a", "string"),)))
        with self.assertRaisesRegex(OntologySchemaError, "string or integer"):
            schema.register_object_type(ObjectType("X", "a", (PropertyDef("a", "number", required=True),)))

    def test_rejects_bad_names_types_and_duplicates(self):
        schema = OntologySchema()
        with self.assertRaisesRegex(OntologySchemaError, "name"):
            schema.register_object_type(ObjectType("1bad", "a", (PropertyDef("a", "string", True),)))
        with self.assertRaisesRegex(OntologySchemaError, "unknown type"):
            schema.register_object_type(ObjectType("X", "a", (PropertyDef("a", "varchar", True),)))
        with self.assertRaisesRegex(OntologySchemaError, "repeats"):
            schema.register_object_type(
                ObjectType("X", "a", (PropertyDef("a", "string", True), PropertyDef("a", "string")))
            )
        self.assertEqual(schema.object_types, {})

    def test_redefinition_bumps_version_and_is_recorded(self):
        schema = OntologySchema()
        self.assertEqual(schema.register_object_type(user_type()).version, 1)
        # Same shape again is a no-op.
        self.assertEqual(schema.register_object_type(user_type()).version, 1)
        changed = schema.register_object_type(user_type(description="people"))
        self.assertEqual(changed.version, 2)
        self.assertEqual(schema.deprecate_object_type("User").version, 3)
        self.assertTrue(schema.object_types["User"].deprecated)
        events = [(h["event"], h["version"]) for h in schema.history]
        self.assertEqual(events, [("registered", 1), ("updated", 2), ("deprecated", 3)])

    def test_record_validation(self):
        st = session_type()
        st.check_record({"session_id": "s1", "status": "open", "turns": 3})
        with self.assertRaisesRegex(OntologySchemaError, "required"):
            st.check_record({"session_id": "s1"})
        with self.assertRaisesRegex(OntologySchemaError, "integer"):
            st.check_record({"session_id": "s1", "status": "open", "turns": "3"})
        with self.assertRaisesRegex(OntologySchemaError, "not boolean"):
            st.check_record({"session_id": "s1", "status": "open", "turns": True})
        with self.assertRaisesRegex(OntologySchemaError, "no properties"):
            st.check_record({"session_id": "s1", "status": "open", "colour": "x"})


class LinkTypeTest(unittest.TestCase):
    def test_link_type_needs_known_types_and_cardinality(self):
        schema = make_schema()
        with self.assertRaisesRegex(OntologySchemaError, "unknown object type"):
            schema.register_link_type(LinkType("x", "BotSession", "Ghost"))
        with self.assertRaisesRegex(OntologySchemaError, "cardinality"):
            schema.register_link_type(LinkType("y", "BotSession", "User", "lots"))
        with self.assertRaisesRegex(OntologySchemaError, "differently"):
            schema.register_link_type(LinkType("belongs_to", "BotSession", "User", "many_to_many"))

    def test_writes_enforce_endpoint_types_and_cardinality(self):
        reg = OntologyRegistry(schema=make_schema())
        u1 = reg.register_object("User", {"user_id": "u1"})
        u2 = reg.register_object("User", {"user_id": "u2"})
        s1 = reg.register_object("BotSession", {"session_id": "s1", "status": "open"})
        s2 = reg.register_object("BotSession", {"session_id": "s2", "status": "open"})
        reg.register_link(s1, u1, "belongs_to")
        reg.register_link(s2, u1, "belongs_to")  # many sessions -> one user is fine
        with self.assertRaisesRegex(OntologySchemaError, "already has a target"):
            reg.register_link(s1, u2, "belongs_to")
        with self.assertRaisesRegex(OntologySchemaError, "joins"):
            reg.register_link(u1, s1, "belongs_to")
        with self.assertRaisesRegex(OntologySchemaError, "unknown link type"):
            reg.register_link(s1, u1, "owns")
        self.assertEqual(len(reg.links), 2)

    def test_one_to_one_limits_both_ends(self):
        schema = make_schema()
        schema.register_link_type(LinkType("profile", "User", "BotSession", "one_to_one"))
        reg = OntologyRegistry(schema=schema)
        u1 = reg.register_object("User", {"user_id": "u1"})
        u2 = reg.register_object("User", {"user_id": "u2"})
        s1 = reg.register_object("BotSession", {"session_id": "s1", "status": "open"})
        reg.register_link(u1, s1, "profile")
        with self.assertRaisesRegex(OntologySchemaError, "already exists"):
            reg.register_link(u1, s1, "profile")
        with self.assertRaisesRegex(OntologySchemaError, "target already has a source"):
            reg.register_link(u2, s1, "profile")


class ObjectWriteTest(unittest.TestCase):
    def test_primary_key_unique_and_immutable(self):
        reg = OntologyRegistry(schema=make_schema())
        oid = reg.register_object("User", {"user_id": "u1"})
        with self.assertRaisesRegex(OntologySchemaError, "already exists"):
            reg.register_object("User", {"user_id": "u1"})
        reg.update_object(oid, {"handle": "neo"})
        self.assertEqual(reg.objects[oid].properties["handle"], "neo")
        with self.assertRaisesRegex(OntologySchemaError, "primary key"):
            reg.update_object(oid, {"user_id": "u9"})
        with self.assertRaisesRegex(OntologySchemaError, "string"):
            reg.update_object(oid, {"handle": 5})
        self.assertEqual(reg.objects[oid].properties, {"user_id": "u1", "handle": "neo"})

    def test_deprecated_type_refuses_new_objects(self):
        schema = make_schema()
        schema.deprecate_object_type("User")
        reg = OntologyRegistry(schema=schema)
        with self.assertRaisesRegex(OntologySchemaError, "deprecated"):
            reg.register_object("User", {"user_id": "u1"})
        with self.assertRaisesRegex(OntologySchemaError, "unknown object type"):
            reg.register_object("Ghost", {})


class MetricDefinitionTest(unittest.TestCase):
    def test_metric_validation(self):
        schema = make_schema()
        schema.register_metric(MetricDefinition("avg_turns", "BotSession", "avg", property="turns"))
        schema.register_metric(
            MetricDefinition(
                "handoff_rate", "BotSession", "ratio", numerator_filter={"handed_off": True}
            )
        )
        with self.assertRaisesRegex(OntologySchemaError, "differently"):
            schema.register_metric(MetricDefinition("avg_turns", "BotSession", "max", property="turns"))
        with self.assertRaisesRegex(OntologySchemaError, "not numeric"):
            schema.register_metric(MetricDefinition("m1", "BotSession", "sum", property="status"))
        with self.assertRaisesRegex(OntologySchemaError, "needs a property"):
            schema.register_metric(MetricDefinition("m2", "BotSession", "avg"))
        with self.assertRaisesRegex(OntologySchemaError, "numerator_filter"):
            schema.register_metric(MetricDefinition("m3", "BotSession", "ratio"))
        with self.assertRaisesRegex(OntologySchemaError, "unknown property"):
            schema.register_metric(MetricDefinition("m4", "BotSession", "count", filter={"nope": 1}))
        with self.assertRaisesRegex(OntologySchemaError, "unknown aggregation"):
            schema.register_metric(MetricDefinition("m5", "BotSession", "median", property="turns"))
        self.assertEqual(sorted(schema.metrics), ["avg_turns", "handoff_rate"])


class PersistenceRoundTripTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "nested" / "ontology.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_round_trip_keeps_schema_objects_and_links(self):
        schema = make_schema()
        schema.register_metric(MetricDefinition("avg_turns", "BotSession", "avg", property="turns"))
        reg = OntologyRegistry(OntologyPersistence(self.path), schema=schema)
        reg.save()
        u = reg.register_object("User", {"user_id": "u1"})
        s = reg.register_object("BotSession", {"session_id": "s1", "status": "open", "turns": 4})
        reg.register_link(s, u, "belongs_to")

        again = OntologyRegistry(OntologyPersistence(self.path))
        self.assertEqual(again.to_dict(), reg.to_dict())
        self.assertEqual(again.schema.object_types["BotSession"], schema.object_types["BotSession"])
        self.assertIn("avg_turns", again.schema.metrics)
        # The reloaded store still enforces the schema.
        with self.assertRaisesRegex(OntologySchemaError, "already has a target"):
            again.register_link(s, again.register_object("User", {"user_id": "u2"}), "belongs_to")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])  # no temp files left

    def test_corrupt_file_is_an_error_not_an_empty_store(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(OntologyPersistenceError):
            OntologyRegistry(OntologyPersistence(self.path))
        self.path.write_text(json.dumps({"format": 99}), encoding="utf-8")
        with self.assertRaisesRegex(OntologySchemaError, "format"):
            OntologyRegistry(OntologyPersistence(self.path))

    def test_empty_path_refused(self):
        with self.assertRaises(ValueError):
            OntologyPersistence("")

    def test_no_persistence_writes_nothing(self):
        reg = OntologyRegistry()
        reg.register_object("Anything", {"x": 1})
        self.assertEqual(len(reg.objects), 1)


if __name__ == "__main__":
    unittest.main()
