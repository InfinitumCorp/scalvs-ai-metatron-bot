import json
import tempfile
import unittest
from pathlib import Path

from scalvs_metatron.ontology_domain import build_metatron_lineage, build_metatron_schema
from scalvs_metatron.ontology_lineage import (
    MAX_DEPTH,
    LineageError,
    LineageGraph,
    derive_schema_lineage,
    metric_fields,
    node_id,
    split_node_id,
)
from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.persistence import OntologyPersistence


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        self.now += 1.0
        return self.now


def chain():
    """Untyped chain: source:a -> transform:t -> object:X -> consumer:c."""
    g = LineageGraph(clock=FakeClock())
    a = g.add_node("source", "a")
    t = g.add_node("transform", "t")
    x = g.add_node("object", "X")
    c = g.add_node("consumer", "c")
    g.add_edge(a, t)
    g.add_edge(t, x, "writes")
    g.add_edge(x, c, "reads")
    return g, a, t, x, c


class NodeIdTests(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(node_id("field", "BotSession.status"), "field:BotSession.status")
        self.assertEqual(split_node_id("field:BotSession.status"), ("field", "BotSession.status"))

    def test_rejects_bad_kind_and_names(self):
        for kind, name in (("table", "x"), ("source", ""), ("source", "a b"), ("source", "../x"), ("source", " x")):
            with self.assertRaises(LineageError):
                node_id(kind, name)
        for bad in ("nocolon", 5, None, "nope:x"):
            with self.assertRaises(LineageError):
                split_node_id(bad)

    def test_lineage_error_is_schema_error(self):
        self.assertTrue(issubclass(LineageError, OntologySchemaError))


class GraphTests(unittest.TestCase):
    def test_nodes_have_audit_fields_and_are_idempotent(self):
        g = LineageGraph(clock=FakeClock())
        nid = g.add_node("source", "feed", description="d", actor="alice")
        node = g.nodes[nid]
        self.assertEqual(node["recorded_by"], "alice")
        self.assertEqual(node["created_at"], node["updated_at"])
        events = len(g.events)
        self.assertEqual(g.add_node("source", "feed"), nid)
        self.assertEqual(len(g.events), events)
        g.add_node("source", "feed", description="new")
        self.assertEqual(g.nodes[nid]["description"], "new")
        self.assertGreater(g.nodes[nid]["updated_at"], g.nodes[nid]["created_at"])
        self.assertEqual(g.events[-1]["event"], "node_updated")

    def test_field_name_needs_object_prefix(self):
        with self.assertRaises(LineageError):
            LineageGraph().add_node("field", "status")

    def test_actor_required(self):
        with self.assertRaises(LineageError):
            LineageGraph().add_node("source", "x", actor=" ")

    def test_edge_validation(self):
        g, a, t, x, c = chain()
        with self.assertRaises(LineageError):
            g.add_edge(a, "source:missing")
        with self.assertRaises(LineageError):
            g.add_edge(a, a)
        with self.assertRaises(LineageError):
            g.add_edge(a, c, "bogus")
        with self.assertRaises(LineageError):
            g.add_edge(a, c, transform=x)  # not a transform node

    def test_cycle_refused(self):
        g, a, t, x, c = chain()
        with self.assertRaises(LineageError):
            g.add_edge(c, a)
        with self.assertRaises(LineageError):
            g.add_edge(x, t)
        self.assertNotIn((c, a), g.edges)

    def test_load_rejects_cyclic_store(self):
        g, a, t, x, c = chain()
        data = g.to_dict()
        back = dict(g.edges[(a, t)])
        back["upstream"], back["downstream"] = c, a
        data["edges"] = list(data["edges"]) + [back]
        with self.assertRaises(LineageError):
            LineageGraph()._load(data)

    def test_edge_idempotent_refreshes_timestamp(self):
        g, a, t, x, c = chain()
        before = dict(g.edges[(a, t)])
        n_events = len(g.events)
        g.add_edge(a, t)
        after = g.edges[(a, t)]
        self.assertEqual(after["created_at"], before["created_at"])
        self.assertGreater(after["updated_at"], before["updated_at"])
        self.assertEqual(len(g.events), n_events)

    def test_remove_edge(self):
        g, a, t, x, c = chain()
        g.remove_edge(x, c)
        self.assertEqual(g.downstream(a), [
            {"id": t, "kind": "transform", "name": "t", "depth": 1, "path": [a, t]},
            {"id": x, "kind": "object", "name": "X", "depth": 2, "path": [a, t, x]},
        ])
        self.assertEqual(g.events[-1]["event"], "edge_removed")
        with self.assertRaises(LineageError):
            g.remove_edge(x, c)

    def test_remove_edge_requires_actor_and_failure_is_side_effect_free(self):
        g, a, t, x, c = chain()
        n_events, n_edges = len(g.events), len(g.edges)
        with self.assertRaises(LineageError):
            g.remove_edge(x, c, actor=" ")
        with self.assertRaises(LineageError):
            g.remove_edge(c, x)  # wrong direction
        self.assertEqual(len(g.events), n_events)
        self.assertEqual(len(g.edges), n_edges)
        g.remove_edge(x, c, actor="bob")
        self.assertEqual(g.events[-1]["actor"], "bob")


class QueryTests(unittest.TestCase):
    def test_upstream_and_downstream(self):
        g, a, t, x, c = chain()
        self.assertEqual([n["id"] for n in g.downstream(a)], [t, x, c])
        self.assertEqual([n["id"] for n in g.upstream(c)], [x, t, a])
        self.assertEqual(g.upstream(c)[-1]["path"], [c, x, t, a])
        self.assertEqual([n["id"] for n in g.downstream(a, max_depth=1)], [t])
        self.assertEqual(g.upstream(a), [])

    def test_depth_validation(self):
        g, a, *_ = chain()
        for bad in (0, MAX_DEPTH + 1, True, "2"):
            with self.assertRaises(LineageError):
                g.downstream(a, bad)
        with self.assertRaises(LineageError):
            g.downstream("source:nope")

    def test_diamond_reports_each_node_once_at_shortest_depth(self):
        g = LineageGraph()
        a, b, c, d = (g.add_node("source", n) for n in "abcd")
        g.add_edge(a, b)
        g.add_edge(a, c)
        g.add_edge(b, d)
        g.add_edge(c, d)
        g.add_edge(a, d)
        down = g.downstream(a)
        self.assertEqual([n["id"] for n in down], [b, c, d])
        self.assertEqual(down[-1]["depth"], 1)

    def test_edges_of(self):
        g, a, t, x, c = chain()
        e = g.edges_of(t)
        self.assertEqual([(i["upstream"], i["downstream"]) for i in e["upstream"]], [(a, t)])
        self.assertEqual([(i["upstream"], i["downstream"]) for i in e["downstream"]], [(t, x)])


class SchemaLineageTests(unittest.TestCase):
    def setUp(self):
        self.schema = build_metatron_schema()

    def test_schema_bound_nodes_must_exist(self):
        g = LineageGraph(schema=self.schema)
        g.add_node("object", "BotSession")
        g.add_node("field", "BotSession.status")
        g.add_node("metric", "resolution_rate")
        for kind, name in (("object", "Nope"), ("field", "BotSession.nope"), ("metric", "nope")):
            with self.assertRaises(OntologySchemaError):
                g.add_node(kind, name)

    def test_metric_fields(self):
        m = self.schema.metrics
        self.assertEqual(metric_fields(m["resolution_rate"]), ["resolved", "status"])
        self.assertEqual(metric_fields(m["average_turns"]), ["turns"])
        self.assertEqual(metric_fields(m["session_count"]), [])

    def test_derived_impact_of_a_field(self):
        g = derive_schema_lineage(LineageGraph(schema=self.schema), self.schema)
        impact = g.impact_analysis("field:BotSession.status")
        self.assertEqual(impact["metrics"], ["metric:resolution_rate"])
        impact = g.impact_analysis("field:BotSession.handed_off")
        self.assertEqual(impact["metrics"], ["metric:handoff_rate"])
        # dropping the whole object type hits all of its metrics
        impact = g.impact_analysis("object:BotSession")
        for m in ("resolution_rate", "handoff_rate", "average_turns", "session_count"):
            self.assertIn(f"metric:{m}", impact["metrics"])
        self.assertNotIn("metric:tool_call_failure_rate", impact["metrics"])
        self.assertIn("field:BotSession.turns", impact["by_kind"]["field"])

    def test_derive_is_idempotent(self):
        g = derive_schema_lineage(LineageGraph(), self.schema)
        counts = (len(g.nodes), len(g.edges), len(g.events))
        derive_schema_lineage(g, self.schema)
        self.assertEqual((len(g.nodes), len(g.edges), len(g.events)), counts)


class MetatronLineageTests(unittest.TestCase):
    def test_source_column_impact_reaches_metrics_and_consumers(self):
        g = build_metatron_lineage(LineageGraph(schema=build_metatron_schema()))
        impact = g.impact_analysis("source:bot.session_state")
        self.assertIn("transform:session_state_sync", impact["by_kind"]["transform"])
        self.assertEqual(
            sorted(impact["metrics"]),
            ["metric:average_turns", "metric:handoff_rate", "metric:resolution_rate"],
        )
        self.assertEqual(impact["consumers"], ["consumer:agent.metatron", "consumer:report.support_kpis"])
        tool = g.impact_analysis("source:bot.tool_log.status")
        self.assertEqual(tool["metrics"], ["metric:tool_call_failure_rate"])
        self.assertEqual(tool["consumers"], ["consumer:report.tool_health"])

    def test_provenance_of_a_metric(self):
        g = build_metatron_lineage(LineageGraph())
        ids = {n["id"] for n in g.upstream("metric:handoff_rate")}
        self.assertTrue({
            "field:BotSession.handed_off",
            "object:BotSession",
            "transform:session_state_sync",
            "source:bot.session_state",
        } <= ids)
        self.assertNotIn("source:bot.tool_log", ids)

    def test_seed_is_idempotent(self):
        g = build_metatron_lineage(LineageGraph())
        counts = (len(g.nodes), len(g.edges), len(g.events))
        build_metatron_lineage(g)
        self.assertEqual((len(g.nodes), len(g.edges), len(g.events)), counts)


class PersistenceTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lineage.json"
            g = build_metatron_lineage(LineageGraph(OntologyPersistence(path)))
            self.assertTrue(path.exists())
            loaded = LineageGraph(OntologyPersistence(path))
            self.assertEqual(loaded.to_dict(), g.to_dict())
            self.assertEqual(
                loaded.impact_analysis("field:ToolCall.status"),
                g.impact_analysis("field:ToolCall.status"),
            )
            loaded.add_edge("metric:average_turns", "consumer:report.support_kpis", "reads", actor="bob")
            again = LineageGraph(OntologyPersistence(path))
            self.assertIn(("metric:average_turns", "consumer:report.support_kpis"), again.edges)
            self.assertEqual(again.events[-1]["actor"], "bob")

    def test_rejects_corrupt_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lineage.json"
            cases = [
                {"format": 99},
                {"format": 1, "nodes": [{"no_id": 1}]},
                {"format": 1, "nodes": [], "edges": [{"upstream": "source:a", "downstream": "source:b", "kind": "feeds"}]},
                {
                    "format": 1,
                    "nodes": [{"id": "source:a"}, {"id": "source:b"}],
                    "edges": [
                        {"upstream": "source:a", "downstream": "source:b", "kind": "feeds"},
                        {"upstream": "source:b", "downstream": "source:a", "kind": "feeds"},
                    ],
                },
                {
                    "format": 1,
                    "nodes": [{"id": "source:a"}, {"id": "source:b"}],
                    "edges": [{"upstream": "source:a", "downstream": "source:b", "kind": "teleports"}],
                },
            ]
            for data in cases:
                path.write_text(json.dumps(data))
                with self.subTest(data=data), self.assertRaises(LineageError):
                    LineageGraph(OntologyPersistence(path))


if __name__ == "__main__":
    unittest.main()
