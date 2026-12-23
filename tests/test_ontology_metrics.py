import tempfile
import unittest
from pathlib import Path

from scalvs_metatron.ontology import OntologyRegistry
from scalvs_metatron.ontology_domain import (
    LINK_TYPES,
    METRICS,
    OBJECT_TYPES,
    build_metatron_schema,
    create_metatron_registry,
)
from scalvs_metatron.ontology_metrics import (
    describe_metric,
    evaluate_metric,
    matches,
    search_objects,
)
from scalvs_metatron.ontology_schema import MetricDefinition, OntologySchemaError
from scalvs_metatron.persistence import OntologyPersistence

# Deterministic fixture: (session_id, user, channel, status, resolved, handed_off, turns)
SESSIONS = [
    ("s1", "u1", "telegram", "closed", True, False, 4),
    ("s2", "u1", "telegram", "closed", False, True, 10),
    ("s3", "u2", "web", "closed", True, False, 6),
    ("s4", "u2", "web", "open", None, None, 2),
    ("s5", "u3", "telegram", "closed", True, True, None),
]


def seeded(registry=None):
    registry = registry or create_metatron_registry()
    users = {}
    for uid in ("u1", "u2", "u3"):
        users[uid] = registry.register_object("User", {"user_id": uid, "handle": "h-" + uid})
    for sid, uid, channel, status, resolved, handed_off, turns in SESSIONS:
        props = {"session_id": sid, "user_id": uid, "channel": channel, "status": status}
        if resolved is not None:
            props["resolved"] = resolved
        if handed_off is not None:
            props["handed_off"] = handed_off
        if turns is not None:
            props["turns"] = turns
        oid = registry.register_object("BotSession", props)
        registry.register_link(oid, users[uid], "session_belongs_to_user")
    return registry


class DomainSchemaTests(unittest.TestCase):
    def test_seed_has_required_types_links_and_metrics(self):
        schema = build_metatron_schema()
        for name in ("BotSession", "User", "Message", "Intent", "ToolCall", "KnowledgeItem"):
            self.assertIn(name, schema.object_types)
        for name in ("session_belongs_to_user", "session_has_message", "message_triggered_tool_call"):
            self.assertIn(name, schema.link_types)
        for name in ("resolution_rate", "handoff_rate", "average_turns"):
            self.assertIn(name, schema.metrics)
        self.assertEqual(len(schema.object_types), len(OBJECT_TYPES))
        self.assertEqual(len(schema.link_types), len(LINK_TYPES))
        self.assertEqual(len(schema.metrics), len(METRICS))

    def test_seed_is_idempotent(self):
        schema = build_metatron_schema()
        history = len(schema.history)
        build_metatron_schema(schema)
        self.assertEqual(len(schema.history), history)
        self.assertTrue(all(t.version == 1 for t in schema.object_types.values()))

    def test_domain_cardinality_enforced(self):
        registry = create_metatron_registry()
        u1 = registry.register_object("User", {"user_id": "u1"})
        u2 = registry.register_object("User", {"user_id": "u2"})
        s = registry.register_object("BotSession", {"session_id": "s", "user_id": "u1", "status": "open"})
        registry.register_link(s, u1, "session_belongs_to_user")
        with self.assertRaises(OntologySchemaError):
            registry.register_link(s, u2, "session_belongs_to_user")
        m = registry.register_object("Message", {"message_id": "m", "session_id": "s", "role": "user"})
        registry.register_link(s, m, "session_has_message")
        s2 = registry.register_object("BotSession", {"session_id": "s2", "user_id": "u1", "status": "open"})
        with self.assertRaises(OntologySchemaError):
            registry.register_link(s2, m, "session_has_message")
        with self.assertRaises(OntologySchemaError):
            registry.register_link(m, s, "session_has_message")

    def test_metric_filter_value_type_checked(self):
        schema = build_metatron_schema()
        with self.assertRaises(OntologySchemaError):
            schema.register_metric(MetricDefinition(
                name="bad", object_type="BotSession", aggregation="count", filter={"turns": "many"}))
        with self.assertRaises(OntologySchemaError):
            schema.register_metric(MetricDefinition(
                name="bad2", object_type="BotSession", aggregation="ratio",
                numerator_filter={"resolved": 1}))

    def test_persisted_registry_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ontology.json"
            seeded(create_metatron_registry(OntologyPersistence(path)))
            reopened = create_metatron_registry(OntologyPersistence(path))
            self.assertEqual(len(reopened.objects), 8)
            self.assertEqual(len(reopened.links), 5)
            self.assertAlmostEqual(evaluate_metric(reopened, "resolution_rate"), 0.75)
            self.assertTrue(all(t.version == 1 for t in reopened.schema.object_types.values()))


class MetricEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.registry = seeded()

    def test_resolution_rate_over_closed_sessions(self):
        # closed: s1 s2 s3 s5; resolved: s1 s3 s5
        self.assertAlmostEqual(evaluate_metric(self.registry, "resolution_rate"), 3 / 4)

    def test_handoff_rate_over_all_sessions(self):
        self.assertAlmostEqual(evaluate_metric(self.registry, "handoff_rate"), 2 / 5)

    def test_average_turns_skips_missing(self):
        self.assertAlmostEqual(evaluate_metric(self.registry, "average_turns"), (4 + 10 + 6 + 2) / 4)

    def test_count_and_where(self):
        self.assertEqual(evaluate_metric(self.registry, "session_count"), 5)
        self.assertEqual(evaluate_metric(self.registry, "session_count", where={"channel": "web"}), 2)

    def test_rate_metrics_respect_where(self):
        # telegram closed: s1 s2 s5; resolved: s1 s5
        self.assertAlmostEqual(
            evaluate_metric(self.registry, "resolution_rate", where={"channel": "telegram"}), 2 / 3)
        self.assertAlmostEqual(
            evaluate_metric(self.registry, "handoff_rate", where={"channel": "web"}), 0.0)

    def test_empty_denominator_is_none(self):
        self.assertIsNone(evaluate_metric(self.registry, "tool_call_failure_rate"))
        self.assertIsNone(evaluate_metric(self.registry, "average_turns", where={"channel": "sms"}))
        self.assertEqual(evaluate_metric(self.registry, "session_count", where={"channel": "sms"}), 0)

    def test_group_by_single_property(self):
        rows = evaluate_metric(self.registry, "resolution_rate", group_by="channel")
        self.assertEqual(rows, [
            {"group": {"channel": "telegram"}, "value": 2 / 3},
            {"group": {"channel": "web"}, "value": 1.0},
        ])

    def test_group_by_multiple_and_none_last(self):
        rows = evaluate_metric(self.registry, "session_count", group_by=["channel", "handed_off"])
        self.assertEqual([(r["group"]["channel"], r["group"]["handed_off"], r["value"]) for r in rows], [
            ("telegram", False, 1), ("telegram", True, 2), ("web", False, 1), ("web", None, 1),
        ])

    def test_unknown_metric_and_properties_rejected(self):
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, "nope")
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, "session_count", group_by="colour")
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, "session_count", group_by=[])
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(self.registry, "session_count", where={"colour": "x"})
        with self.assertRaises(OntologySchemaError):
            evaluate_metric(OntologyRegistry(), "session_count")

    def test_bool_does_not_match_int(self):
        self.assertFalse(matches({"x": 1}, {"x": True}))
        self.assertFalse(matches({"x": True}, {"x": 1}))
        self.assertTrue(matches({"x": True}, {"x": True}))
        self.assertTrue(matches({}, {"x": None}))

    def test_describe_metric(self):
        d = describe_metric(self.registry, "resolution_rate")
        self.assertEqual(d["aggregation"], "ratio")
        self.assertEqual(d["filter"], {"status": "closed"})
        self.assertEqual(d["numerator_filter"], {"resolved": True})


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.registry = seeded()

    def test_filtered_search_is_stable(self):
        found = search_objects(self.registry, "BotSession", {"user_id": "u1"})
        self.assertEqual([o.properties["session_id"] for o in found], ["s1", "s2"])
        self.assertEqual(len(search_objects(self.registry, "BotSession", limit=3)), 3)
        self.assertEqual(search_objects(self.registry, "BotSession", {"status": "archived"}), [])

    def test_search_validation(self):
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, "Nope")
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, "BotSession", {"colour": "x"})
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, "BotSession", limit=-1)
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, "BotSession", limit=True)

    def test_limit_zero_and_non_dict_where(self):
        self.assertEqual(search_objects(self.registry, "BotSession", limit=0), [])
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, "BotSession", ["status"])
        with self.assertRaises(OntologySchemaError):
            search_objects(self.registry, "BotSession", limit="3")


if __name__ == "__main__":
    unittest.main()

    def test_limit_applies_after_filter_in_order(self):
        found = search_objects(self.registry, "BotSession", {"channel": "telegram"}, limit=2)
        self.assertEqual([o.properties["session_id"] for o in found], ["s1", "s2"])
        found = search_objects(self.registry, "BotSession", {"channel": "web"}, limit=1)
        self.assertEqual([o.properties["session_id"] for o in found], ["s3"])
