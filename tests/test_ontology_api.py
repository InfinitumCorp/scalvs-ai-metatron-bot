import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from scalvs_metatron.ontology import OntologyRegistry
from scalvs_metatron.ontology_actions import (
    ActionEngine,
    PolicyRule,
    PolicySet,
    Principal,
)
from scalvs_metatron.ontology_api import (
    ApiError,
    OntologyService,
    create_metatron_service,
    make_handler,
    make_http_server,
)

ADMIN = Principal("ops", ("admin",))
BOT = Principal("metatron", ("bot",))
AGENT_TG = Principal("alice", ("support_agent",), {"channel": "telegram"})
AGENT_WEB = Principal("bob", ("support_agent",), {"channel": "web"})
ANALYST = Principal("ana", ("analyst",))
NOBODY = Principal("eve", ("guest",))

RESTRICTED_POLICIES = PolicySet((
    PolicyRule("admin_all", roles=("admin",)),
    PolicyRule("agent_read", roles=("support_agent",), actions=("read",),
               object_types=("BotSession", "Message", "User", "ToolCall", "KnowledgeItem")),
    PolicyRule("deny_web_sessions", effect="deny", roles=("support_agent",), actions=("read",),
               object_types=("BotSession",), row_filter={"channel": "web"}),
))


def seeded(policies=None):
    service = create_metatron_service(policies=policies)
    r = service.registry
    ids = {}
    ids["u1"] = r.register_object("User", {"user_id": "u1", "handle": "@kim", "locale": "en"})
    ids["u2"] = r.register_object("User", {"user_id": "u2", "handle": "@lee", "locale": "ru"})
    ids["s1"] = r.register_object("BotSession", {
        "session_id": "s1", "user_id": "u1", "channel": "telegram", "status": "open", "turns": 4})
    ids["s2"] = r.register_object("BotSession", {
        "session_id": "s2", "user_id": "u1", "channel": "web", "status": "closed",
        "resolved": True, "handed_off": False, "turns": 6})
    ids["s3"] = r.register_object("BotSession", {
        "session_id": "s3", "user_id": "u2", "channel": "telegram", "status": "closed",
        "resolved": False, "handed_off": True, "turns": 8})
    ids["m1"] = r.register_object("Message", {
        "message_id": "m1", "session_id": "s1", "role": "user", "text": "refund pls", "sent_at": 100})
    ids["m2"] = r.register_object("Message", {
        "message_id": "m2", "session_id": "s2", "role": "bot", "text": "done"})
    ids["refund"] = r.register_object("Intent", {"intent_id": "refund", "label": "Refund"})
    ids["billing"] = r.register_object("Intent", {"intent_id": "billing", "label": "Billing"})
    ids["c1"] = r.register_object("ToolCall", {
        "call_id": "c1", "message_id": "m1", "tool_name": "lookup", "status": "ok", "latency_ms": 120})
    ids["c2"] = r.register_object("ToolCall", {
        "call_id": "c2", "message_id": "m2", "tool_name": "refund", "status": "error", "latency_ms": 80})
    ids["k1"] = r.register_object("KnowledgeItem", {"item_id": "k1", "title": "Refund policy"})
    for source, target, link_type in (
        ("s1", "u1", "session_belongs_to_user"),
        ("s2", "u1", "session_belongs_to_user"),
        ("s3", "u2", "session_belongs_to_user"),
        ("s1", "m1", "session_has_message"),
        ("s2", "m2", "session_has_message"),
        ("m1", "c1", "message_triggered_tool_call"),
        ("m2", "c2", "message_triggered_tool_call"),
        ("m1", "refund", "message_has_intent"),
        ("c1", "k1", "tool_call_used_knowledge"),
    ):
        r.register_link(ids[source], ids[target], link_type)
    return service, ids


class ServiceSetupTests(unittest.TestCase):
    def test_service_requires_a_schema(self):
        with self.assertRaises(ValueError):
            OntologyService(OntologyRegistry())

    def test_service_rejects_an_engine_on_another_registry(self):
        service, _ = seeded()
        other = create_metatron_service().registry
        engine = ActionEngine(other, PolicySet())
        with self.assertRaises(ValueError):
            OntologyService(service.registry, engine)

    def test_handle_requires_a_principal(self):
        service, _ = seeded()
        with self.assertRaises(TypeError):
            service.handle("ops", "GET", "/ontology/schema")

    def test_handle_requires_string_method_and_path(self):
        service, _ = seeded()
        with self.assertRaises(TypeError):
            service.handle(ADMIN, None, "/ontology/schema")
        with self.assertRaises(TypeError):
            service.handle(ADMIN, "GET", None)

    def test_non_object_body_is_rejected(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session", [1, 2])
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_body")

    def test_unknown_route_and_method(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/nope")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, body = service.handle(ADMIN, "POST", "/ontology/schema")
        self.assertEqual((status, body["error"]["code"]), (405, "method_not_allowed"))

    def test_query_string_in_path_is_parsed(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession?where=%7B%22status%22%3A%22closed%22%7D")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)


class SchemaRouteTests(unittest.TestCase):
    def test_admin_sees_the_full_metatron_schema(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/schema")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        schema = body["schema"]
        names = [t["name"] for t in schema["object_types"]]
        self.assertEqual(names, ["User", "BotSession", "Message", "Intent", "ToolCall", "KnowledgeItem"])
        link_names = {l["name"] for l in schema["link_types"]}
        self.assertIn("session_belongs_to_user", link_names)
        self.assertIn("message_triggered_tool_call", link_names)
        metric_names = {m["name"] for m in schema["metrics"]}
        self.assertIn("resolution_rate", metric_names)
        self.assertIn("average_turns", metric_names)
        # The canonical definition travels with the metadata.
        resolution = next(m for m in schema["metrics"] if m["name"] == "resolution_rate")
        self.assertEqual(resolution["aggregation"], "ratio")
        self.assertEqual(resolution["numerator_filter"], {"resolved": True})

    def test_guest_cannot_read_the_schema(self):
        service, _ = seeded()
        status, body = service.handle(NOBODY, "GET", "/ontology/schema")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "forbidden")

    def test_schema_is_filtered_by_readable_types(self):
        service, _ = seeded(RESTRICTED_POLICIES)
        status, body = service.handle(AGENT_TG, "GET", "/ontology/schema")
        self.assertEqual(status, 200)
        # No role grants support_agent reads on Intent, so it is not advertised.
        names = {t["name"] for t in body["schema"]["object_types"]}
        self.assertNotIn("Intent", names)
        self.assertIn("BotSession", names)
        for link in body["schema"]["link_types"]:
            self.assertIn(link["source_type"], names)
            self.assertIn(link["target_type"], names)


class ObjectReadTests(unittest.TestCase):
    def test_search_returns_all_rows_for_admin(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 3)
        self.assertEqual([o["properties"]["session_id"] for o in body["objects"]], ["s1", "s2", "s3"])

    def test_search_where_and_limit(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession",
                                      query={"where": json.dumps({"status": "closed"}), "limit": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["objects"][0]["properties"]["session_id"], "s2")

    def test_search_rejects_unknown_property_and_bad_type(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession",
                                      query={"where": json.dumps({"nope": 1})})
        self.assertEqual((status, body["error"]["code"]), (400, "validation_error"))
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession",
                                      query={"where": json.dumps({"turns": "four"})})
        self.assertEqual((status, body["error"]["code"]), (400, "validation_error"))

    def test_search_rejects_malformed_where_and_limit(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession", query={"where": "{not json"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        for limit in ("0", "10001", "abc", "-1"):
            status, body = service.handle(ADMIN, "GET", "/ontology/objects/BotSession", query={"limit": limit})
            self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"), limit)

    def test_unknown_object_type_is_404(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/Spaceship")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))

    def test_guest_cannot_search(self):
        service, _ = seeded()
        status, body = service.handle(NOBODY, "GET", "/ontology/objects/BotSession")
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))

    def test_analyst_gets_masked_columns(self):
        service, _ = seeded()
        status, body = service.handle(ANALYST, "GET", "/ontology/objects/Message")
        self.assertEqual(status, 200)
        for row in body["objects"]:
            self.assertNotIn("text", row["properties"])
            self.assertIn("message_id", row["properties"])
        status, body = service.handle(ANALYST, "GET", "/ontology/objects/User")
        self.assertEqual(status, 200)
        for row in body["objects"]:
            self.assertNotIn("handle", row["properties"])
            self.assertIn("user_id", row["properties"])

    def test_where_on_a_masked_column_matches_nothing(self):
        service, _ = seeded()
        status, body = service.handle(ANALYST, "GET", "/ontology/objects/Message",
                                      query={"where": json.dumps({"text": "refund pls"})})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 0)

    def test_support_agent_handle_is_masked(self):
        service, _ = seeded()
        status, body = service.handle(AGENT_TG, "GET", "/ontology/objects/User")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        for row in body["objects"]:
            self.assertNotIn("handle", row["properties"])

    def test_get_object_by_type_and_key(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/objects/Intent/refund")
        self.assertEqual(status, 200)
        self.assertEqual(body["object"]["properties"]["label"], "Refund")

    def test_get_object_by_id(self):
        service, ids = seeded()
        status, body = service.handle(ADMIN, "GET", f"/ontology/objects/BotSession/{ids['s1']}")
        self.assertEqual(status, 200)
        self.assertEqual(body["object"]["id"], ids["s1"])

    def test_get_object_wrong_type_or_missing_is_404(self):
        service, ids = seeded()
        status, _ = service.handle(ADMIN, "GET", f"/ontology/objects/Message/{ids['s1']}")
        self.assertEqual(status, 404)
        status, _ = service.handle(ADMIN, "GET", "/ontology/objects/Intent/unknown")
        self.assertEqual(status, 404)

    def test_row_hidden_by_policy_is_404(self):
        service, ids = seeded(RESTRICTED_POLICIES)
        status, _ = service.handle(AGENT_TG, "GET", f"/ontology/objects/BotSession/{ids['s2']}")
        self.assertEqual(status, 404)
        status, body = service.handle(AGENT_TG, "GET", "/ontology/objects/BotSession")
        self.assertEqual(status, 200)
        self.assertEqual([o["properties"]["session_id"] for o in body["objects"]], ["s1", "s3"])


class MetricRouteTests(unittest.TestCase):
    def test_list_metrics(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/metrics")
        self.assertEqual(status, 200)
        names = {m["name"] for m in body["metrics"]}
        self.assertEqual(names, {"resolution_rate", "handoff_rate", "average_turns", "session_count",
                                 "tool_call_failure_rate"})

    def test_metric_values_come_from_the_governed_definition(self):
        service, _ = seeded()
        _, body = service.handle(ADMIN, "GET", "/ontology/metrics/resolution_rate")
        self.assertEqual(body["value"], 0.5)
        _, body = service.handle(ADMIN, "GET", "/ontology/metrics/handoff_rate")
        self.assertAlmostEqual(body["value"], 1 / 3)
        _, body = service.handle(ADMIN, "GET", "/ontology/metrics/average_turns")
        self.assertEqual(body["value"], 6.0)
        _, body = service.handle(ADMIN, "GET", "/ontology/metrics/session_count")
        self.assertEqual(body["value"], 3)
        _, body = service.handle(ADMIN, "GET", "/ontology/metrics/tool_call_failure_rate")
        self.assertEqual(body["value"], 0.5)
        self.assertEqual(body["metric"]["unit"], "ratio")

    def test_metric_group_by_and_where(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/metrics/average_turns",
                                      query={"group_by": "channel"})
        self.assertEqual(status, 200)
        rows = {r["group"]["channel"]: r["value"] for r in body["rows"]}
        self.assertEqual(rows, {"telegram": 6.0, "web": 6.0})
        status, body = service.handle(ADMIN, "GET", "/ontology/metrics/session_count",
                                      query={"group_by": "status,channel"})
        self.assertEqual(status, 200)
        groups = {(r["group"]["status"], r["group"]["channel"]): r["value"] for r in body["rows"]}
        self.assertEqual(groups, {("open", "telegram"): 1, ("closed", "web"): 1, ("closed", "telegram"): 1})
        status, body = service.handle(ADMIN, "GET", "/ontology/metrics/average_turns",
                                      query={"where": json.dumps({"channel": "web"})})
        self.assertEqual(body["value"], 6.0)

    def test_metric_errors(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/metrics/unknown_metric")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, body = service.handle(ADMIN, "GET", "/ontology/metrics/average_turns",
                                      query={"group_by": "nope"})
        self.assertEqual((status, body["error"]["code"]), (400, "validation_error"))
        status, body = service.handle(NOBODY, "GET", "/ontology/metrics/resolution_rate")
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))

    def test_analyst_can_evaluate_metrics_but_guest_cannot_list(self):
        service, _ = seeded()
        status, body = service.handle(ANALYST, "GET", "/ontology/metrics/resolution_rate")
        self.assertEqual((status, body["value"]), (200, 0.5))
        status, body = service.handle(NOBODY, "GET", "/ontology/metrics")
        self.assertEqual(status, 403)


class GraphRouteTests(unittest.TestCase):
    def test_neighbours_both_directions(self):
        service, ids = seeded()
        status, body = service.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{ids['s1']}")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        self.assertEqual({row["object"]["properties"].get("user_id") or row["object"]["properties"].get("message_id")
                          for row in body["neighbours"]}, {"u1", "m1"})

    def test_neighbours_filters(self):
        service, ids = seeded()
        _, body = service.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{ids['s1']}",
                                 query={"link_types": "session_belongs_to_user"})
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["neighbours"][0]["object"]["type"], "User")
        _, body = service.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{ids['s1']}",
                                 query={"direction": "out", "object_type": "Message"})
        self.assertEqual(body["count"], 1)
        _, body = service.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{ids['s1']}",
                                 query={"direction": "in"})
        self.assertEqual(body["count"], 0)

    def test_neighbours_masks_columns(self):
        service, ids = seeded()
        _, body = service.handle(ANALYST, "GET", f"/ontology/graph/neighbours/{ids['s1']}")
        targets = {row["object"]["type"]: row["object"]["properties"] for row in body["neighbours"]}
        self.assertNotIn("text", targets["Message"])
        self.assertNotIn("handle", targets["User"])
        _, body = service.handle(ANALYST, "GET", f"/ontology/graph/neighbours/{ids['m1']}")
        types = {row["object"]["type"] for row in body["neighbours"]}
        self.assertIn("Intent", types)
        intent = next(row["object"]["properties"] for row in body["neighbours"]
                      if row["object"]["type"] == "Intent")
        self.assertEqual(intent["label"], "Refund")

    def test_neighbours_errors(self):
        service, ids = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/graph/neighbours/not-an-object")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, body = service.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{ids['s1']}",
                                      query={"direction": "sideways"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{ids['s1']}",
                                      query={"link_types": "no_such_link"})
        self.assertEqual((status, body["error"]["code"]), (400, "validation_error"))

    def test_expand_depth_limits(self):
        service, ids = seeded()
        _, body = service.handle(ADMIN, "GET", f"/ontology/graph/expand/{ids['s1']}?max_depth=2")
        self.assertEqual(body["count"], 5)
        _, body = service.handle(ADMIN, "GET", f"/ontology/graph/expand/{ids['s1']}?max_depth=3")
        self.assertEqual(body["count"], 7)
        _, body = service.handle(ADMIN, "GET", f"/ontology/graph/expand/{ids['s1']}",
                                 query={"max_depth": "2", "direction": "out"})
        self.assertEqual(body["count"], 4)
        self.assertEqual({row["depth"] for row in body["objects"]}, {1, 2})
        status, body = service.handle(ADMIN, "GET", f"/ontology/graph/expand/{ids['s1']}?max_depth=9")
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))

    def test_find_paths(self):
        service, ids = seeded()
        status, body = service.handle(
            ADMIN, "GET", f"/ontology/graph/paths/{ids['s1']}/{ids['k1']}",
            query={"direction": "out", "max_depth": "3"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)
        path = body["paths"][0]
        self.assertEqual([hop["link_type"] for hop in path],
                         ["session_has_message", "message_triggered_tool_call", "tool_call_used_knowledge"])
        self.assertEqual(path[0]["from"], ids["s1"])
        self.assertEqual(path[-1]["to"], ids["k1"])

    def test_find_paths_respects_depth_and_limit(self):
        service, ids = seeded()
        _, body = service.handle(
            ADMIN, "GET", f"/ontology/graph/paths/{ids['s1']}/{ids['k1']}",
            query={"direction": "out", "max_depth": "2"},
        )
        self.assertEqual(body["count"], 0)
        status, body = service.handle(
            ADMIN, "GET", f"/ontology/graph/paths/{ids['s1']}/{ids['k1']}",
            query={"limit": "0"},
        )
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))

    def test_find_paths_rejects_bad_direction_and_oversized_limit(self):
        service, ids = seeded()
        url = f"/ontology/graph/paths/{ids['s1']}/{ids['k1']}"
        for query in ({"direction": "sideways"}, {"limit": "1000000"}, {"max_depth": "abc"}):
            status, body = service.handle(ADMIN, "GET", url, query=query)
            self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"), query)

    def test_traversal_never_routes_through_hidden_rows(self):
        service, ids = seeded(RESTRICTED_POLICIES)
        # u1 belongs to s2 (web, hidden from support agents); the path to m2
        # runs through s2 and must not be returned.
        status, body = service.handle(
            AGENT_TG, "GET", f"/ontology/graph/paths/{ids['u1']}/{ids['m2']}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 0)
        _, body = service.handle(AGENT_TG, "GET", f"/ontology/graph/expand/{ids['u1']}?max_depth=3")
        reached = {row["object"]["properties"].get("session_id") or row["object"]["properties"].get("message_id")
                   for row in body["objects"]}
        self.assertNotIn("s2", reached)
        self.assertNotIn("m2", reached)
        for row in body["objects"]:
            self.assertNotEqual(row["via"], ids["s2"])
        status, body = service.handle(AGENT_TG, "GET", f"/ontology/graph/neighbours/{ids['s2']}")
        self.assertEqual(status, 404)


class LineageRouteTests(unittest.TestCase):
    def test_impact_analysis(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/lineage/field:BotSession.status?view=impact")
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertGreaterEqual(result["affected_count"], 1)
        self.assertIn("metric:resolution_rate", result["metrics"])

    def test_upstream_and_downstream(self):
        service, _ = seeded()
        _, body = service.handle(ADMIN, "GET", "/ontology/lineage/metric:resolution_rate?view=upstream")
        ids = {item["id"] for item in body["result"]}
        self.assertIn("field:BotSession.resolved", ids)
        self.assertIn("object:BotSession", ids)
        _, body = service.handle(ADMIN, "GET", "/ontology/lineage/metric:resolution_rate?view=downstream")
        self.assertIn("consumer:report.support_kpis", {item["id"] for item in body["result"]})

    def test_edges_view(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/lineage/field:BotSession.status?view=edges")
        self.assertEqual(status, 200)
        self.assertIn("upstream", body["result"])
        self.assertIn("downstream", body["result"])

    def test_unknown_node_and_bad_view(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/lineage/metric:nope?view=impact")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, body = service.handle(ADMIN, "GET", "/ontology/lineage/metric:resolution_rate?view=sideways")
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))

    def test_lineage_requires_a_read_grant(self):
        service, _ = seeded()
        status, body = service.handle(NOBODY, "GET", "/ontology/lineage/metric:resolution_rate")
        self.assertEqual(status, 403)

    def test_actions_are_in_the_lineage(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/lineage/action:close_session?view=downstream")
        self.assertEqual(status, 200)
        self.assertIn("field:BotSession.status", {item["id"] for item in body["result"]})

    def test_service_without_lineage_answers_404(self):
        service = create_metatron_service()
        service.lineage = None
        status, body = service.handle(ADMIN, "GET", "/ontology/lineage/metric:resolution_rate")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))


class ActionRouteTests(unittest.TestCase):
    def test_dry_run_plans_without_committing(self):
        service, ids = seeded()
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/escalate_to_human",
                                      {"object_key": "s1", "params": {"reason": "vip"}, "dry_run": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["outcome"], "dry_run")
        self.assertEqual(body["result"]["changes"]["handed_off"], {"before": None, "after": True})
        obj = service.registry.find_by_key("BotSession", "s1")
        self.assertNotIn("handed_off", obj.properties)

    def test_commit_then_precondition_rejects_a_second_close(self):
        service, ids = seeded()
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": {"resolved": True}})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["outcome"], "committed")
        obj = service.registry.find_by_key("BotSession", "s1")
        self.assertEqual(obj.properties["status"], "closed")
        self.assertTrue(obj.properties["resolved"])
        self.assertIsInstance(obj.properties["closed_at"], float)
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": {"resolved": False}})
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(body["result"]["outcome"], "rejected")
        self.assertIn("precondition failed", body["result"]["reason"])

    def test_policy_denies_by_role_and_by_attribute(self):
        service, ids = seeded()
        status, body = service.handle(ANALYST, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": {"resolved": True}})
        self.assertEqual(status, 403)
        self.assertEqual(body["result"]["outcome"], "denied")
        # s1 is a telegram session; bob is a web-only support agent.
        status, body = service.handle(AGENT_WEB, "POST", "/ontology/actions/escalate_to_human",
                                      {"object_key": "s1", "params": {"reason": "help"}})
        self.assertEqual(status, 403)
        self.assertEqual(body["result"]["outcome"], "denied")
        # The same agent may act on a session on their own channel.
        status, body = service.handle(AGENT_TG, "POST", "/ontology/actions/escalate_to_human",
                                      {"object_key": "s1", "params": {"reason": "help"}})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["outcome"], "committed")
        self.assertTrue(service.registry.find_by_key("BotSession", "s1").properties["handed_off"])

    def test_tag_intent_sets_property_and_link(self):
        service, ids = seeded()
        status, body = service.handle(BOT, "POST", "/ontology/actions/tag_intent",
                                      {"object_key": "m1", "params": {"intent_id": "billing"}})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["changes"]["intent"], {"before": None, "after": "billing"})
        m1 = service.registry.find_by_key("Message", "m1")
        self.assertEqual(m1.properties["intent"], "billing")
        targets = [l["target"] for l in service.registry.links
                   if l["source"] == ids["m1"] and l["type"] == "message_has_intent"]
        self.assertEqual(targets, [ids["billing"]])

    def test_rejections_are_400(self):
        service, ids = seeded()
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": {"resolved": "yes"}})
        self.assertEqual((status, body["result"]["outcome"]), (400, "rejected"))
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": {"resolved": True, "bogus": 1}})
        self.assertEqual((status, body["result"]["outcome"]), (400, "rejected"))
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s404", "params": {"resolved": True}})
        self.assertEqual((status, body["result"]["outcome"]), (400, "rejected"))
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/explode_session",
                                      {"object_key": "s1", "params": {}})
        self.assertEqual((status, body["result"]["outcome"]), (400, "rejected"))

    def test_malformed_action_body(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": {"resolved": True}, "extra": 1})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "params": [1]})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                      {"object_key": "s1", "dry_run": "yes"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))

    def test_every_outcome_is_audited(self):
        service, ids = seeded()
        service.handle(ADMIN, "POST", "/ontology/actions/escalate_to_human",
                       {"object_key": "s1", "params": {"reason": "vip"}, "dry_run": True})
        service.handle(ANALYST, "POST", "/ontology/actions/close_session",
                       {"object_key": "s1", "params": {"resolved": True}})
        service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                       {"object_key": "s1", "params": {"resolved": True}})
        service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                       {"object_key": "s1", "params": {"resolved": "nope"}})
        outcomes = [entry["outcome"] for entry in service.engine.audit.entries()]
        self.assertEqual(outcomes, ["dry_run", "denied", "committed", "rejected"])
        self.assertTrue(service.engine.audit.verify())


class ToolTests(unittest.TestCase):
    def test_describe_tools_lists_reads_and_actions(self):
        service, _ = seeded()
        status, body = service.handle(ADMIN, "GET", "/ontology/tools")
        self.assertEqual(status, 200)
        names = [t["name"] for t in body["tools"]]
        self.assertEqual(names, sorted(names))
        for expected in ("ontology.describe_schema", "ontology.search_objects", "ontology.get_object",
                         "ontology.evaluate_metric", "ontology.list_metrics", "ontology.neighbours",
                         "ontology.expand", "ontology.find_paths", "ontology.impact_analysis",
                         "ontology.audit_log", "ontology.tag_intent", "ontology.escalate_to_human",
                         "ontology.close_session"):
            self.assertIn(expected, names)
        for tool in body["tools"]:
            self.assertEqual(tool["input_schema"]["type"], "object")
            self.assertIn("description", tool)

    def test_tool_listing_requires_a_read_grant(self):
        service, _ = seeded()
        status, _ = service.handle(NOBODY, "GET", "/ontology/tools")
        self.assertEqual(status, 403)

    def test_call_search_and_get_object_tools(self):
        service, _ = seeded()
        status, body = service.call_tool(ADMIN, "ontology.search_objects",
                                         {"object_type": "BotSession", "where": {"status": "closed"}})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["tool"], "ontology.search_objects")
        status, body = service.call_tool(ADMIN, "ontology.get_object", {"object_type": "Intent", "key": "refund"})
        self.assertEqual(status, 200)
        self.assertEqual(body["object"]["properties"]["label"], "Refund")
        status, body = service.call_tool(ADMIN, "ontology.get_object", {"object_type": "Intent", "key": "nope"})
        self.assertEqual(status, 404)

    def test_call_metric_tool(self):
        service, _ = seeded()
        status, body = service.call_tool(ANALYST, "ontology.evaluate_metric",
                                         {"name": "average_turns", "group_by": "channel"})
        self.assertEqual(status, 200)
        self.assertEqual(len(body["rows"]), 2)
        status, body = service.call_tool(ANALYST, "ontology.evaluate_metric", {"name": "resolution_rate"})
        self.assertEqual(body["value"], 0.5)
        status, body = service.call_tool(ANALYST, "ontology.evaluate_metric", {"name": "resolution_rate",
                                                                               "group_by": []})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.call_tool(ANALYST, "ontology.list_metrics", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 5)

    def test_call_graph_and_lineage_tools(self):
        service, ids = seeded()
        status, body = service.call_tool(ADMIN, "ontology.neighbours", {"object_id": ids["s1"]})
        self.assertEqual((status, body["count"]), (200, 2))
        status, body = service.call_tool(ADMIN, "ontology.expand",
                                         {"object_id": ids["s1"], "max_depth": 2, "direction": "out"})
        self.assertEqual((status, body["count"]), (200, 4))
        status, body = service.call_tool(ADMIN, "ontology.find_paths", {
            "source_id": ids["s1"], "target_id": ids["k1"], "direction": "out", "max_depth": 3})
        self.assertEqual((status, body["count"]), (200, 1))
        status, body = service.call_tool(ADMIN, "ontology.impact_analysis",
                                         {"node": "field:BotSession.status"})
        self.assertEqual(status, 200)
        self.assertIn("metric:resolution_rate", body["result"]["metrics"])
        status, body = service.call_tool(ADMIN, "ontology.describe_schema", {})
        self.assertEqual(status, 200)
        self.assertIn("object_types", body["schema"])

    def test_call_action_tool_with_flat_arguments(self):
        service, ids = seeded()
        status, body = service.call_tool(ADMIN, "ontology.escalate_to_human",
                                         {"object_key": "s1", "reason": "vip", "dry_run": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["outcome"], "dry_run")
        self.assertEqual(body["tool"], "ontology.escalate_to_human")
        self.assertNotIn("handed_off", service.registry.find_by_key("BotSession", "s1").properties)
        status, body = service.call_tool(ADMIN, "ontology.escalate_to_human",
                                         {"object_key": "s1", "reason": "vip"})
        self.assertEqual((status, body["result"]["outcome"]), (200, "committed"))

    def test_action_tool_policy_denial(self):
        service, ids = seeded()
        status, body = service.call_tool(ANALYST, "ontology.close_session",
                                         {"object_key": "s1", "resolved": True})
        self.assertEqual(status, 403)
        self.assertEqual(body["result"]["outcome"], "denied")

    def test_tool_errors(self):
        service, ids = seeded()
        status, body = service.call_tool(ADMIN, "ontology.nope", {})
        self.assertEqual((status, body["error"]["code"]), (404, "unknown_tool"))
        status, body = service.call_tool(ADMIN, "nope", {})
        self.assertEqual((status, body["error"]["code"]), (404, "unknown_tool"))
        status, body = service.call_tool(ADMIN, "ontology.search_objects", {"bogus": 1})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.call_tool(ADMIN, "ontology.escalate_to_human",
                                         {"object_key": "s1", "reason": "x", "bogus": 1})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.call_tool(ADMIN, "ontology.escalate_to_human",
                                         {"object_key": "s1", "reason": "x", "dry_run": "yes"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.call_tool(ADMIN, "ontology.search_objects", None)
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        status, body = service.call_tool(ADMIN, "ontology.search_objects", ["x"])
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        with self.assertRaises(TypeError):
            service.call_tool("ops", "ontology.list_metrics", {})
        with self.assertRaises(TypeError):
            service.call_tool(ADMIN, "", {})

    def test_audit_tool_is_admin_only(self):
        service, ids = seeded()
        service.handle(ADMIN, "POST", "/ontology/actions/escalate_to_human",
                       {"object_key": "s1", "params": {"reason": "vip"}})
        status, body = service.call_tool(ANALYST, "ontology.audit_log", {})
        self.assertEqual(status, 403)
        status, body = service.call_tool(ADMIN, "ontology.audit_log", {"action": "escalate_to_human"})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)
        self.assertTrue(body["verified"])


class AuditRouteTests(unittest.TestCase):
    def test_audit_is_admin_only_and_filterable(self):
        service, ids = seeded()
        service.handle(ADMIN, "POST", "/ontology/actions/escalate_to_human",
                       {"object_key": "s1", "params": {"reason": "vip"}})
        service.handle(ANALYST, "POST", "/ontology/actions/close_session",
                       {"object_key": "s1", "params": {"resolved": True}})
        status, body = service.handle(ADMIN, "GET", "/ontology/audit")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        self.assertTrue(body["verified"])
        self.assertEqual(body["head"], service.engine.audit.head)
        status, body = service.handle(ADMIN, "GET", "/ontology/audit", query={"outcome": "denied"})
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["entries"][0]["principal"], "ana")
        status, body = service.handle(ADMIN, "GET", "/ontology/audit", query={"limit": "1"})
        self.assertEqual(len(body["entries"]), 1)
        status, body = service.handle(ADMIN, "GET", "/ontology/audit", query={"limit": "0"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))
        for principal in (ANALYST, BOT, AGENT_TG, NOBODY):
            status, body = service.handle(principal, "GET", "/ontology/audit")
            self.assertEqual((status, body["error"]["code"]), (403, "forbidden"), principal.id)


class PersistenceRoundTripTests(unittest.TestCase):
    def test_service_persists_objects_actions_and_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "ontology.json"
            audit = Path(tmp) / "audit.jsonl"
            lineage = Path(tmp) / "lineage.json"
            service = create_metatron_service(store_path=store, audit_path=audit, lineage_path=lineage)
            r = service.registry
            u1 = r.register_object("User", {"user_id": "u1", "handle": "@kim"})
            s1 = r.register_object("BotSession", {"session_id": "s1", "user_id": "u1", "channel": "telegram",
                                                  "status": "open"})
            r.register_link(s1, u1, "session_belongs_to_user")
            status, body = service.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                          {"object_key": "s1", "params": {"resolved": True}})
            self.assertEqual((status, body["result"]["outcome"]), (200, "committed"))
            self.assertTrue(store.exists())
            self.assertTrue(audit.exists())
            self.assertTrue(lineage.exists())

            reopened = create_metatron_service(store_path=store, audit_path=audit, lineage_path=lineage)
            status, body = reopened.handle(ANALYST, "GET", "/ontology/objects/BotSession")
            self.assertEqual(status, 200)
            self.assertEqual(body["count"], 1)
            self.assertEqual(body["objects"][0]["properties"]["status"], "closed")
            status, body = reopened.handle(ADMIN, "GET", f"/ontology/graph/neighbours/{s1}")
            self.assertEqual(body["count"], 1)
            self.assertEqual(body["neighbours"][0]["object"]["properties"]["user_id"], "u1")
            status, body = reopened.handle(ADMIN, "GET", "/ontology/audit")
            self.assertEqual(body["count"], 1)
            self.assertTrue(body["verified"])
            self.assertEqual(body["entries"][0]["outcome"], "committed")
            status, body = reopened.handle(ADMIN, "GET", "/ontology/lineage/metric:resolution_rate?view=upstream")
            self.assertEqual(status, 200)
            self.assertTrue(body["result"])
            # The persisted schema still validates writes after the round trip.
            status, body = reopened.handle(ADMIN, "POST", "/ontology/actions/close_session",
                                           {"object_key": "s1", "params": {"resolved": True}})
            self.assertEqual((status, body["result"]["outcome"]), (400, "rejected"))


class HttpAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service, cls.ids = seeded()

        def authenticate(headers):
            role = headers.get("x-test-role")
            if role == "boom":
                raise RuntimeError("auth backend down")
            if role is None:
                return None
            return Principal(f"http-{role}", (role,), {"channel": headers.get("x-test-channel", "")})

        cls.server = make_http_server(cls.service, authenticate, port=0, max_body=512)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            send_headers = dict(headers or {})
            if payload is not None:
                send_headers.setdefault("Content-Type", "application/json")
            conn.request(method, path, body=payload, headers=send_headers)
            response = conn.getresponse()
            data = response.read()
            return response.status, json.loads(data.decode("utf-8"))
        finally:
            conn.close()

    def test_get_metric_over_http(self):
        status, body = self.request("GET", "/ontology/metrics/resolution_rate",
                                    headers={"X-Test-Role": "analyst"})
        self.assertEqual(status, 200)
        self.assertEqual(body["value"], 0.5)

    def test_query_parameters_over_http(self):
        status, body = self.request(
            "GET",
            "/ontology/objects/BotSession?where=%7B%22status%22%3A%22closed%22%7D&limit=1",
            headers={"X-Test-Role": "admin"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)

    def test_unknown_route_over_http_is_404_json(self):
        status, body = self.request("GET", "/ontology/nope", headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))

    def test_post_to_read_route_is_rejected_over_http(self):
        status, body = self.request("POST", "/ontology/schema", body={}, headers={"X-Test-Role": "admin"})
        self.assertIn(status, (404, 405))
        self.assertIn("error", body)

    def test_missing_or_failed_auth_is_401(self):
        status, body = self.request("GET", "/ontology/schema")
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))
        status, body = self.request("GET", "/ontology/schema", headers={"X-Test-Role": "boom"})
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))

    def test_post_action_and_policy_status_codes(self):
        status, body = self.request(
            "POST", "/ontology/actions/escalate_to_human",
            body={"object_key": "s1", "params": {"reason": "vip"}, "dry_run": True},
            headers={"X-Test-Role": "admin"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["outcome"], "dry_run")
        status, body = self.request(
            "POST", "/ontology/actions/close_session",
            body={"object_key": "s1", "params": {"resolved": True}},
            headers={"X-Test-Role": "analyst"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["result"]["outcome"], "denied")
        status, body = self.request(
            "POST", "/ontology/tools/ontology.search_objects",
            body={"object_type": "BotSession"},
            headers={"X-Test-Role": "admin"},
        )
        self.assertEqual((status, body["count"]), (200, 3))

    def test_http_error_mapping(self):
        status, body = self.request("GET", "/ontology/nope", headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, body = self.request("POST", "/ontology/schema", body={}, headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["error"]["code"]), (405, "method_not_allowed"))
        status, body = self.request("GET", "/ontology/schema", headers={"X-Test-Role": "guest"})
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))

    def test_invalid_json_and_non_object_body(self):
        status, body = self.request("POST", "/ontology/actions/close_session", raw=b"{not json",
                                    headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_json"))
        status, body = self.request("POST", "/ontology/actions/close_session", raw=b"[1,2]",
                                    headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_body"))
        status, body = self.request("POST", "/ontology/actions/close_session", raw=b"",
                                    headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["result"]["outcome"]), (400, "rejected"))

    def test_body_size_limit(self):
        big = json.dumps({"object_key": "s1", "params": {"reason": "x" * 600}}).encode()
        status, body = self.request("POST", "/ontology/actions/escalate_to_human", raw=big,
                                    headers={"X-Test-Role": "admin"})
        self.assertEqual((status, body["error"]["code"]), (413, "payload_too_large"))

    def _raw_post(self, length_header):
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall((
                "POST /ontology/actions/close_session HTTP/1.1\r\nHost: x\r\n"
                "X-Test-Role: admin\r\nContent-Length: %s\r\nConnection: close\r\n\r\n" % length_header
            ).encode())
            data = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        head, _, payload = data.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(payload.decode("utf-8"))

    def test_invalid_content_length_is_rejected(self):
        status, body = self._raw_post("abc")
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))

    def test_negative_content_length_is_rejected(self):
        status, body = self._raw_post("-5")
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_argument"))

    def test_unexpected_handler_error_becomes_a_500_body(self):
        service = create_metatron_service()

        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        service.handle = boom
        server = make_http_server(service, lambda headers: ADMIN, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", "/ontology/schema")
            response = conn.getresponse()
            body = json.loads(response.read().decode("utf-8"))
            conn.close()
            self.assertEqual((response.status, body["error"]["code"]), (500, "internal_error"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_handler_factory_validates_arguments(self):
        with self.assertRaises(TypeError):
            make_handler("not a service", lambda h: None)
        with self.assertRaises(TypeError):
            make_handler(self.service, None)
        with self.assertRaises(ValueError):
            make_handler(self.service, lambda h: None, max_body=0)


if __name__ == "__main__":
    unittest.main()
