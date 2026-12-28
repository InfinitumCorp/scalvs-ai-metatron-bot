import tempfile
import unittest
from pathlib import Path

from scalvs_metatron import ontology_traversal
from scalvs_metatron.ontology import OntologyRegistry
from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_schema import OntologySchemaError
from scalvs_metatron.ontology_traversal import (
    MAX_DEPTH,
    expand,
    find_paths,
    neighbours,
    shortest_path,
)
from scalvs_metatron.persistence import OntologyPersistence


def build(registry=None):
    """Deterministic fixture graph over the Metatron domain.

    u1 <- s1 -> m1 -> t1 -> k1
                m1 -> t2 -> k1
          s1 -> m2 -> i_billing
    u1 <- s2 -> m3 -> i_billing
    """
    r = registry or create_metatron_registry()
    ids = {}
    ids["u1"] = r.register_object("User", {"user_id": "u1", "handle": "alice"})
    for sid in ("s1", "s2"):
        ids[sid] = r.register_object(
            "BotSession", {"session_id": sid, "user_id": "u1", "channel": "telegram", "status": "open"}
        )
        r.register_link(ids[sid], ids["u1"], "session_belongs_to_user")
    for mid, sid in (("m1", "s1"), ("m2", "s1"), ("m3", "s2")):
        ids[mid] = r.register_object(
            "Message", {"message_id": mid, "session_id": sid, "role": "user", "text": "hi " + mid}
        )
        r.register_link(ids[sid], ids[mid], "session_has_message")
    ids["i_billing"] = r.register_object("Intent", {"intent_id": "billing", "label": "Billing"})
    r.register_link(ids["m2"], ids["i_billing"], "message_has_intent")
    r.register_link(ids["m3"], ids["i_billing"], "message_has_intent")
    ids["k1"] = r.register_object("KnowledgeItem", {"item_id": "k1", "title": "Refunds"})
    for tid in ("t1", "t2"):
        ids[tid] = r.register_object("ToolCall", {"call_id": tid, "message_id": "m1", "tool_name": "kb_search", "status": "ok"})
        r.register_link(ids["m1"], ids[tid], "message_triggered_tool_call")
        r.register_link(ids[tid], ids["k1"], "tool_call_used_knowledge")
    return r, ids


class NeighbourTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_outgoing_and_incoming(self):
        out = neighbours(self.r, self.ids["s1"], direction="out")
        self.assertEqual(
            [(n["link_type"], n["object"]["properties"].get("message_id") or n["object"]["type"]) for n in out],
            [("session_belongs_to_user", "User"), ("session_has_message", "m1"), ("session_has_message", "m2")],
        )
        users_sessions = neighbours(self.r, self.ids["u1"], "session_belongs_to_user", direction="in")
        self.assertEqual([n["object"]["properties"]["session_id"] for n in users_sessions], ["s1", "s2"])
        self.assertTrue(all(n["direction"] == "in" for n in users_sessions))

    def test_filters_by_link_type_and_object_type(self):
        msgs = neighbours(self.r, self.ids["s1"], object_type="Message")
        self.assertEqual(len(msgs), 2)
        only_user = neighbours(self.r, self.ids["s1"], link_types=["session_belongs_to_user"])
        self.assertEqual([n["object"]["type"] for n in only_user], ["User"])

    def test_both_direction_default(self):
        rows = neighbours(self.r, self.ids["m1"])
        self.assertEqual(
            sorted(n["object"]["type"] for n in rows), ["BotSession", "ToolCall", "ToolCall"]
        )

    def test_rejects_bad_input(self):
        with self.assertRaises(OntologySchemaError):
            neighbours(self.r, "nope")
        with self.assertRaises(OntologySchemaError):
            neighbours(self.r, self.ids["s1"], direction="sideways")
        with self.assertRaises(OntologySchemaError):
            neighbours(self.r, self.ids["s1"], link_types=["not_a_link"])
        with self.assertRaises(OntologySchemaError):
            neighbours(self.r, self.ids["s1"], object_type="NotAType")

    def test_result_is_a_copy(self):
        row = neighbours(self.r, self.ids["s1"], object_type="User")[0]
        row["object"]["properties"]["handle"] = "mallory"
        self.assertEqual(self.r.objects[self.ids["u1"]].properties["handle"], "alice")


class ExpandTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_depth_limit_respected(self):
        one = expand(self.r, self.ids["s1"], max_depth=1, direction="out")
        self.assertEqual({row["depth"] for row in one}, {1})
        self.assertEqual(len(one), 3)
        two = expand(self.r, self.ids["s1"], max_depth=2, direction="out")
        types = sorted(row["object"]["type"] for row in two if row["depth"] == 2)
        self.assertEqual(types, ["Intent", "ToolCall", "ToolCall"])

    def test_each_object_once_at_shortest_depth(self):
        rows = expand(self.r, self.ids["s1"], max_depth=4, direction="out")
        ids = [row["object"]["id"] for row in rows]
        self.assertEqual(len(ids), len(set(ids)))
        k1 = next(row for row in rows if row["object"]["id"] == self.ids["k1"])
        self.assertEqual(k1["depth"], 3)
        self.assertEqual(k1["via"], self.ids["t1"])
        self.assertNotIn(self.ids["s1"], ids)

    def test_both_directions_reach_sibling_session(self):
        rows = expand(self.r, self.ids["s1"], max_depth=2)
        s2 = next(row for row in rows if row["object"]["id"] == self.ids["s2"])
        self.assertEqual((s2["depth"], s2["via"]), (2, self.ids["u1"]))

    def test_depth_validation(self):
        for bad in (0, -1, MAX_DEPTH + 1, True, "2", 1.5):
            with self.assertRaises(OntologySchemaError):
                expand(self.r, self.ids["s1"], max_depth=bad)


class PathTests(unittest.TestCase):
    def setUp(self):
        self.r, self.ids = build()

    def test_multi_hop_paths_shortest_first(self):
        paths = find_paths(self.r, self.ids["u1"], self.ids["k1"], max_depth=4)
        self.assertEqual(len(paths), 2)  # via t1 and via t2
        for path in paths:
            self.assertEqual(
                [h["link_type"] for h in path],
                ["session_belongs_to_user", "session_has_message",
                 "message_triggered_tool_call", "tool_call_used_knowledge"],
            )
            self.assertEqual(path[0]["direction"], "in")
            self.assertEqual(path[0]["from"], self.ids["u1"])
            self.assertEqual(path[-1]["to"], self.ids["k1"])
            for a, b in zip(path, path[1:]):
                self.assertEqual(a["to"], b["from"])

    def test_depth_limit_cuts_paths(self):
        self.assertEqual(find_paths(self.r, self.ids["u1"], self.ids["k1"], max_depth=3), [])
        self.assertIsNone(shortest_path(self.r, self.ids["u1"], self.ids["k1"], max_depth=3))

    def test_direction_matters(self):
        self.assertEqual(find_paths(self.r, self.ids["u1"], self.ids["k1"], direction="out"), [])
        self.assertEqual(len(find_paths(self.r, self.ids["s1"], self.ids["k1"], direction="out")), 2)

    def test_paths_are_simple_and_limited(self):
        paths = find_paths(self.r, self.ids["m2"], self.ids["m3"], max_depth=MAX_DEPTH)
        shortest = paths[0]
        self.assertEqual([h["link_type"] for h in shortest], ["message_has_intent", "message_has_intent"])
        for path in paths:
            visited = [path[0]["from"]] + [h["to"] for h in path]
            self.assertEqual(len(visited), len(set(visited)))
        self.assertEqual(len(find_paths(self.r, self.ids["m2"], self.ids["m3"], limit=1)), 1)
        with self.assertRaises(OntologySchemaError):
            find_paths(self.r, self.ids["m2"], self.ids["m3"], limit=0)

    def test_link_type_restriction(self):
        path = shortest_path(
            self.r, self.ids["m2"], self.ids["m3"],
            link_types=["session_has_message", "session_belongs_to_user"],
        )
        self.assertEqual(
            [h["link_type"] for h in path],
            ["session_has_message", "session_belongs_to_user", "session_belongs_to_user", "session_has_message"],
        )

    def test_same_object_is_empty_path(self):
        self.assertEqual(find_paths(self.r, self.ids["s1"], self.ids["s1"]), [[]])

    def test_budget_stops_runaway_search(self):
        old = ontology_traversal.MAX_EXPANSIONS
        ontology_traversal.MAX_EXPANSIONS = 3
        try:
            with self.assertRaises(OntologySchemaError):
                find_paths(self.r, self.ids["u1"], self.ids["k1"], max_depth=MAX_DEPTH)
        finally:
            ontology_traversal.MAX_EXPANSIONS = old


class PersistenceAndUntypedTests(unittest.TestCase):
    def test_traversal_after_persistence_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OntologyPersistence(Path(tmp) / "ontology.json")
            _, ids = build(create_metatron_registry(store))
            reloaded = create_metatron_registry(OntologyPersistence(Path(tmp) / "ontology.json"))
            paths = find_paths(reloaded, ids["u1"], ids["k1"])
            self.assertEqual(len(paths), 2)

    def test_untyped_registry_traversal(self):
        r = OntologyRegistry()
        a = r.register_object("A", {"n": 1})
        b = r.register_object("B", {"n": 2})
        c = r.register_object("C", {"n": 3})
        r.register_link(a, b, "ab")
        r.register_link(b, c, "bc")
        self.assertEqual([row["object"]["id"] for row in expand(r, a, 2, direction="out")], [b, c])
        self.assertEqual(len(shortest_path(r, c, a)), 2)
        self.assertEqual(neighbours(r, b, link_types="bc"), [
            {"link_type": "bc", "direction": "out", "object": {"id": c, "type": "C", "properties": {"n": 3}}}
        ])


if __name__ == "__main__":
    unittest.main()


class DepthValidationTests(unittest.TestCase):
    def test_bad_depths_rejected(self):
        r, ids = build()
        for bad in (0, -1, MAX_DEPTH + 1, True, "2", 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(OntologySchemaError):
                    shortest_path(r, ids["s1"], ids["u1"], max_depth=bad)


class ShortestPathEdgeTests(unittest.TestCase):
    def test_unreachable_when_direction_and_depth_block(self):
        r, ids = build()
        # u1 -> k1 needs 4+ hops; depth 2 must report unreachable.
        self.assertIsNone(shortest_path(r, ids["u1"], ids["k1"], max_depth=2))
        # With enough depth it is reachable and every hop is a typed link.
        path = shortest_path(r, ids["u1"], ids["k1"], max_depth=6)
        self.assertIsNotNone(path)
        self.assertGreaterEqual(len(path), 4)

    def test_outgoing_only_cannot_go_backwards(self):
        r, ids = build()
        self.assertIsNone(shortest_path(r, ids["k1"], ids["s1"], direction="out"))


class ShortestPathUnknownTests(unittest.TestCase):
    def test_unknown_target_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            shortest_path(r, ids["s1"], "nope:missing")

    def test_unknown_source_rejected(self):
        r, ids = build()
        with self.assertRaises(OntologySchemaError):
            shortest_path(r, "nope:missing", ids["s1"])


class DirectionValidationTests(unittest.TestCase):
    def test_bad_direction_rejected(self):
        r, ids = build()
        for bad in ("sideways", "", None, 1):
            with self.assertRaises(OntologySchemaError):
                neighbours(r, ids["s1"], direction=bad)
            with self.assertRaises(OntologySchemaError):
                expand(r, ids["s1"], direction=bad)


class DepthValidationTests(unittest.TestCase):
    def test_bad_depth_rejected(self):
        r, ids = build()
        for bad in (-1, "2", None):
            with self.assertRaises(OntologySchemaError):
                expand(r, ids["s1"], max_depth=bad)


class FindPathsLimitTests(unittest.TestCase):
    def test_bad_limit_rejected(self):
        r, ids = build()
        for bad in (0, -1, True, "3", None, 10**9):
            with self.assertRaises(OntologySchemaError):
                find_paths(r, ids["s1"], ids["i_billing"], limit=bad)

    def test_paths_shortest_first(self):
        r, ids = build()
        paths = find_paths(r, ids["u1"], ids["i_billing"], max_depth=6)
        self.assertTrue(paths)
        lengths = [len(p) for p in paths]
        self.assertEqual(lengths, sorted(lengths))


class FindPathsSimpleTests(unittest.TestCase):
    def test_paths_never_revisit_a_node_and_respect_limit(self):
        r, ids = build()
        paths = find_paths(r, ids["u1"], ids["i_billing"], max_depth=6)
        self.assertTrue(paths)
        for path in paths:
            nodes = [path[0]["from"]] + [h["to"] for h in path]
            self.assertEqual(len(nodes), len(set(nodes)))
        self.assertEqual(len(find_paths(r, ids["u1"], ids["i_billing"], max_depth=6, limit=1)), 1)

    def test_same_source_and_target_is_single_empty_path(self):
        r, ids = build()
        self.assertEqual(find_paths(r, ids["u1"], ids["u1"]), [[]])
