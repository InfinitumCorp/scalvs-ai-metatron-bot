import json
import tempfile
import unittest
from pathlib import Path

from scalvs_metatron.ontology_actions import (
    GENESIS_HASH,
    ActionEngine,
    ActionError,
    ActionParam,
    ActionType,
    AuditLog,
    AuditLogError,
    LinkEdit,
    PolicyRule,
    PolicySet,
    Principal,
    register_action_lineage,
)
from scalvs_metatron.ontology_domain import (
    build_metatron_lineage,
    create_metatron_action_engine,
    create_metatron_registry,
    metatron_action_types,
)
from scalvs_metatron.ontology_lineage import LineageGraph, node_id
from scalvs_metatron.persistence import OntologyPersistence


class FakeClock:
    def __init__(self, start=5000.0):
        self.now = start

    def __call__(self):
        self.now += 1.0
        return self.now


ADMIN = Principal("ops", ("admin",))
BOT = Principal("metatron", ("bot",))
AGENT_TG = Principal("alice", ("support_agent",), {"channel": "telegram"})
AGENT_WEB = Principal("bob", ("support_agent",), {"channel": "web"})
ANALYST = Principal("ana", ("analyst",))
NOBODY = Principal("eve", ("guest",))


def seeded(registry=None, audit=None):
    engine = create_metatron_action_engine(registry=registry, audit=audit)
    engine._clock = FakeClock()
    r = engine.registry
    r.register_object("User", {"user_id": "u1", "handle": "@kim"})
    r.register_object("BotSession", {"session_id": "s1", "user_id": "u1", "status": "open", "channel": "telegram"})
    r.register_object("BotSession", {"session_id": "s2", "user_id": "u1", "status": "closed", "channel": "web"})
    r.register_object("Message", {"message_id": "m1", "session_id": "s1", "role": "user", "text": "refund pls"})
    r.register_object("Intent", {"intent_id": "refund", "label": "Refund"})
    r.register_object("Intent", {"intent_id": "billing", "label": "Billing"})
    return engine


def props(engine, obj_type, key):
    return engine.registry.find_by_key(obj_type, key).properties


class ActionDefinitionTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_metatron_registry()

    def test_seeded_actions_validate_and_describe_as_tools(self):
        engine = create_metatron_action_engine(registry=self.registry)
        names = [d["name"] for d in engine.describe()]
        self.assertEqual(names, ["ontology.close_session", "ontology.escalate_to_human", "ontology.tag_intent"])
        close = engine.describe()[0]
        self.assertEqual(close["input_schema"]["required"], ["resolved"])
        self.assertEqual(close["input_schema"]["properties"]["resolved"], {"type": "boolean", "description": "Whether the user's need was met."})
        self.assertFalse(close["input_schema"]["additionalProperties"])

    def test_rejects_bad_definitions(self):
        engine = ActionEngine(self.registry, PolicySet())
        bad = [
            ActionType("x", "Nope", sets={"a": 1}),
            ActionType("x", "BotSession", sets={"nope": 1}),
            ActionType("x", "BotSession", sets={"session_id": "y"}),
            ActionType("x", "BotSession"),
            ActionType("x", "BotSession", sets={"status": "$param:missing"}),
            ActionType("x", "BotSession", params=(ActionParam("n", "integer"),), sets={"status": "$param:n"}),
            ActionType("x", "BotSession", sets={"status": "$bogus"}),
            ActionType("x", "BotSession", preconditions={"nope": 1}, sets={"status": "closed"}),
            ActionType("x", "BotSession", preconditions={"status": {"gt": 1}}, sets={"status": "closed"}),
            ActionType("x", "BotSession", params=(ActionParam("a", "string"), ActionParam("a", "string")), sets={"status": "closed"}),
            ActionType("x", "BotSession", link=LinkEdit("message_has_intent", "k"), params=(ActionParam("k", "string"),)),
            ActionType("x y", "BotSession", sets={"status": "closed"}),
        ]
        for action in bad:
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    engine.register(action)

    def test_needs_a_schema(self):
        from scalvs_metatron.ontology import OntologyRegistry

        with self.assertRaises(ActionError):
            ActionEngine(OntologyRegistry(), PolicySet())

    def test_redefining_an_action_differently_is_refused(self):
        engine = create_metatron_action_engine(registry=self.registry)
        engine.register(metatron_action_types()[0])  # identical: no-op
        with self.assertRaises(ActionError):
            engine.register(ActionType("tag_intent", "Message", sets={"text": "x"}))


class ActionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.engine = seeded()

    def test_close_session_commits_and_audits(self):
        res = self.engine.apply(AGENT_TG, "close_session", object_key="s1", params={"resolved": True, "reason": "done"})
        self.assertEqual(res.outcome, "committed", res.reason)
        p = props(self.engine, "BotSession", "s1")
        self.assertEqual((p["status"], p["resolved"], p["close_reason"]), ("closed", True, "done"))
        self.assertIsInstance(p["closed_at"], float)
        entry = self.engine.audit.entries()[-1]
        self.assertEqual(entry["outcome"], "committed")
        self.assertEqual(entry["principal"], "alice")
        self.assertEqual(entry["object_key"], "s1")
        self.assertEqual(entry["changes"]["status"], {"before": "open", "after": "closed"})
        self.assertEqual(entry["hash"], res.audit_hash)

    def test_mixed_type_param_keys_are_rejected_and_audited(self):
        res = self.engine.apply(ADMIN, "close_session", object_key="s1", params={1: "a", "x": 2})
        self.assertEqual(res.outcome, "rejected")
        self.assertIn("no parameters", res.reason)
        self.assertEqual(self.engine.audit.entries()[-1]["outcome"], "rejected")
        self.assertEqual(props(self.engine, "BotSession", "s1")["status"], "open")

    def test_dry_run_returns_plan_without_committing(self):
        before = dict(props(self.engine, "BotSession", "s1"))
        res = self.engine.apply(ADMIN, "close_session", object_key="s1", params={"resolved": False}, dry_run=True)
        self.assertEqual(res.outcome, "dry_run")
        self.assertTrue(res.ok)
        self.assertEqual(res.changes["status"], {"before": "open", "after": "closed"})
        self.assertNotIn("close_reason", res.changes)  # omitted optional param leaves property alone
        self.assertEqual(props(self.engine, "BotSession", "s1"), before)
        self.assertTrue(self.engine.audit.entries()[-1]["dry_run"])

    def test_dry_run_close_session_does_not_alter_audit_chain_head_on_state(self):
        before = dict(props(self.engine, "BotSession", "s1"))
        n = len(self.engine.audit.entries())
        res = self.engine.apply(ADMIN, "close_session", object_key="s1", params={"resolved": True}, dry_run=True)
        self.assertEqual(res.outcome, "dry_run")
        self.assertEqual(len(self.engine.audit.entries()), n + 1)
        self.assertEqual(props(self.engine, "BotSession", "s1"), before)
        self.assertTrue(self.engine.audit.verify())

    def test_dry_run_then_commit_keeps_audit_chain_valid(self):
        self.engine.apply(ADMIN, "close_session", object_key="s1", params={"resolved": True}, dry_run=True)
        res = self.engine.apply(ADMIN, "close_session", object_key="s1", params={"resolved": True})
        self.assertEqual(res.outcome, "committed", res.reason)
        entries = self.engine.audit.entries()
        self.assertEqual([e["dry_run"] for e in entries[-2:]], [True, False])
        self.assertTrue(self.engine.audit.verify())

    def test_tag_intent_links_and_retags(self):
        msg = self.engine.registry.find_by_key("Message", "m1")
        res = self.engine.apply(BOT, "tag_intent", object_key="m1", params={"intent_id": "refund"})
        self.assertEqual(res.outcome, "committed", res.reason)
        links = [l for l in self.engine.registry.links if l["type"] == "message_has_intent"]
        self.assertEqual(len(links), 1)
        res = self.engine.apply(BOT, "tag_intent", object_id=msg.id, params={"intent_id": "billing"})
        self.assertEqual(res.outcome, "committed", res.reason)
        self.assertEqual([c["op"] for c in res.link_changes], ["remove", "add"])
        links = [l for l in self.engine.registry.links if l["type"] == "message_has_intent"]
        billing = self.engine.registry.find_by_key("Intent", "billing")
        self.assertEqual(links, [{"source": msg.id, "target": billing.id, "type": "message_has_intent"}])
        self.assertEqual(msg.properties["intent"], "billing")

    def test_tag_intent_with_unknown_intent_is_rejected_atomically(self):
        res = self.engine.apply(BOT, "tag_intent", object_key="m1", params={"intent_id": "ghost"})
        self.assertEqual(res.outcome, "rejected")
        self.assertNotIn("intent", props(self.engine, "Message", "m1"))

    def test_preconditions(self):
        res = self.engine.apply(ADMIN, "close_session", object_key="s2", params={"resolved": True})
        self.assertEqual(res.outcome, "rejected")
        self.assertIn("precondition", res.reason)
        ok = self.engine.apply(BOT, "escalate_to_human", object_key="s1", params={"reason": "angry"})
        self.assertEqual(ok.outcome, "committed", ok.reason)
        again = self.engine.apply(BOT, "escalate_to_human", object_key="s1", params={"reason": "angry"})
        self.assertEqual(again.outcome, "rejected")

    def test_parameter_validation(self):
        cases = [
            ({}, "required"),
            ({"resolved": 1}, "boolean"),
            ({"resolved": True, "extra": 1}, "no parameters"),
            ({"resolved": True, "reason": "x" * 5000}, "longer"),
        ]
        for params, needle in cases:
            with self.subTest(params=params):
                res = self.engine.apply(ADMIN, "close_session", object_key="s1", params=params)
                self.assertEqual(res.outcome, "rejected")
                self.assertIn(needle, res.reason)
        self.assertEqual(props(self.engine, "BotSession", "s1")["status"], "open")

    def test_choices(self):
        param = ActionParam("level", "string", choices=("low", "high"))
        param.check("low")
        with self.assertRaises(ValueError):
            param.check("mid")

    def test_target_resolution_errors(self):
        msg = self.engine.registry.find_by_key("Message", "m1")
        for kwargs in ({}, {"object_id": "x", "object_key": "s1"}, {"object_key": "zzz"}, {"object_id": msg.id}):
            with self.subTest(kwargs=kwargs):
                res = self.engine.apply(ADMIN, "close_session", params={"resolved": True}, **kwargs)
                self.assertEqual(res.outcome, "rejected")
        res = self.engine.apply(ADMIN, "launch_rockets", object_key="s1")
        self.assertEqual(res.outcome, "rejected")
        self.assertEqual(self.engine.audit.entries()[-1]["action"], "launch_rockets")

    def test_unserialisable_params_are_audited_safely(self):
        res = self.engine.apply(ADMIN, "close_session", object_key="s1", params={"resolved": float("nan"), "x": {1, 2}})
        self.assertEqual(res.outcome, "rejected")
        self.assertTrue(self.engine.audit.verify())


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.engine = seeded()

    def test_default_deny(self):
        res = self.engine.apply(NOBODY, "close_session", object_key="s1", params={"resolved": True})
        self.assertEqual(res.outcome, "denied")
        self.assertEqual(props(self.engine, "BotSession", "s1")["status"], "open")
        self.assertEqual(self.engine.audit.entries()[-1]["outcome"], "denied")

    def test_rbac_bot_cannot_close(self):
        res = self.engine.apply(BOT, "close_session", object_key="s1", params={"resolved": True})
        self.assertEqual(res.outcome, "denied")

    def test_abac_row_level_channel_match(self):
        denied = self.engine.apply(AGENT_WEB, "escalate_to_human", object_key="s1", params={"reason": "x"})
        self.assertEqual(denied.outcome, "denied")
        allowed = self.engine.apply(AGENT_TG, "escalate_to_human", object_key="s1", params={"reason": "x"})
        self.assertEqual(allowed.outcome, "committed", allowed.reason)

    def test_denial_precedes_precondition_and_dry_run(self):
        res = self.engine.apply(NOBODY, "close_session", object_key="s2", params={"resolved": True}, dry_run=True)
        self.assertEqual(res.outcome, "denied")
        self.assertEqual(res.changes, {})

    def test_column_level_write_policy(self):
        policies = PolicySet([
            PolicyRule("narrow", roles=("ops",), columns=("status", "resolved", "closed_at")),
        ])
        engine = ActionEngine(self.engine.registry, policies)
        for action in metatron_action_types():
            engine.register(action)
        ops = Principal("o", ("ops",))
        res = engine.apply(ops, "close_session", object_key="s1", params={"resolved": True})
        self.assertEqual(res.outcome, "denied")
        self.assertIn("close_reason", res.reason)
        policies.add(PolicyRule("deny_status", effect="deny", roles=("ops",), columns=("status",)))
        policies.add(PolicyRule("reasons", roles=("ops",), columns=("close_reason",)))
        res = engine.apply(ops, "close_session", object_key="s1", params={"resolved": True})
        self.assertEqual(res.outcome, "denied")
        self.assertIn("deny_status", res.reason)

    def test_duplicate_and_malformed_rules(self):
        with self.assertRaises(ActionError):
            PolicySet([PolicyRule("a"), PolicyRule("a")])
        with self.assertRaises(ActionError):
            PolicyRule("b", effect="maybe")
        with self.assertRaises(ActionError):
            PolicyRule("c", roles="admin")
        with self.assertRaises(ActionError):
            Principal(" ")

    def test_read_masking(self):
        analyst_msgs = self.engine.read(ANALYST, "Message")
        self.assertEqual(len(analyst_msgs), 1)
        self.assertNotIn("text", analyst_msgs[0]["properties"])
        self.assertEqual(analyst_msgs[0]["properties"]["message_id"], "m1")
        self.assertIn("text", self.engine.read(AGENT_TG, "Message")[0]["properties"])
        self.assertNotIn("handle", self.engine.read(AGENT_TG, "User")[0]["properties"])
        self.assertEqual(self.engine.read(ADMIN, "User")[0]["properties"]["handle"], "@kim")
        self.assertEqual(self.engine.read(NOBODY, "User"), [])
        self.assertEqual(len(self.engine.read(ADMIN, "BotSession", limit=1)), 1)
        with self.assertRaises(ValueError):
            self.engine.read(ADMIN, "BotSession", limit=0)

    def test_read_row_level_hide(self):
        self.engine.policies.add(PolicyRule("hide_web", effect="deny", roles=("analyst",), actions=("read",),
                                            object_types=("BotSession",), row_filter={"channel": "web"}))
        keys = [row["properties"]["session_id"] for row in self.engine.read(ANALYST, "BotSession")]
        self.assertEqual(keys, ["s1"])

    def test_read_results_are_copies(self):
        self.engine.registry.update_object(self.engine.registry.find_by_key("Message", "m1").id, {})
        row = self.engine.read(ADMIN, "Message")[0]
        row["properties"]["text"] = "hacked"
        self.assertEqual(props(self.engine, "Message", "m1")["text"], "refund pls")


class AuditLogTests(unittest.TestCase):
    def test_chain_and_genesis(self):
        log = AuditLog(clock=FakeClock())
        self.assertEqual(log.head, GENESIS_HASH)
        a = log.append({"outcome": "committed", "action": "x"})
        b = log.append({"outcome": "denied", "action": "y", "hash": "forged", "seq": 99})
        self.assertEqual(a["prev_hash"], GENESIS_HASH)
        self.assertEqual(b["prev_hash"], a["hash"])
        self.assertEqual(b["seq"], 2)
        self.assertNotEqual(b["hash"], "forged")
        self.assertTrue(log.verify())
        with self.assertRaises(AuditLogError):
            log.append({"outcome": "whatever"})
        for bad in (None, ["outcome"], "ok"):
            with self.subTest(record=bad):
                with self.assertRaises(AuditLogError):
                    log.append(bad)
        self.assertEqual(len(log), 2)

    def test_entries_are_immutable_copies(self):
        log = AuditLog()
        log.append({"outcome": "committed", "params": {"a": 1}})
        log.entries()[0]["params"]["a"] = 2
        self.assertEqual(log.entries()[0]["params"], {"a": 1})
        self.assertFalse(hasattr(log, "delete") or hasattr(log, "update"))
        self.assertEqual(len(log.entries(outcome="committed")), 1)
        self.assertEqual(log.entries(outcome="denied"), [])

    def test_in_memory_tamper_detected(self):
        log = AuditLog()
        log.append({"outcome": "committed", "action": "x"})
        log._entries[0]["action"] = "y"
        self.assertFalse(log.verify())

    def test_binary_and_deeply_nested_files_raise_audit_log_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            path.write_bytes(b"\xff\xfe\x00garbage\n")
            with self.assertRaises(AuditLogError):
                AuditLog(path)
            path.write_text("[" * 200000 + "\n", encoding="utf-8")
            with self.assertRaises(AuditLogError):
                AuditLog(path)
            log = AuditLog(Path(tmp) / "ok.jsonl")
            log.append({"outcome": "committed"})
            (Path(tmp) / "ok.jsonl").write_bytes(b"\xff\xfe")
            self.assertFalse(log.verify())

    def test_entries_returns_copies_and_head_chain_stays_valid(self):
        log = AuditLog(clock=FakeClock())
        log.append({"outcome": "committed", "detail": {"a": 1}})
        got = log.entries()
        got[0]["detail"]["a"] = 99
        got[0]["outcome"] = "tampered"
        self.assertEqual(log.entries()[0]["detail"]["a"], 1)
        self.assertEqual(log.entries(outcome="committed")[0]["seq"], 1)
        self.assertTrue(log.verify())

    def test_verify_false_when_log_file_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            log = AuditLog(path, clock=FakeClock())
            log.append({"outcome": "committed"})
            path.unlink()
            self.assertFalse(log.verify())

    def test_file_round_trip_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit" / "ontology-audit.jsonl"
            log = AuditLog(path, clock=FakeClock())
            for i in range(3):
                log.append({"outcome": "committed", "action": f"a{i}"})
            reloaded = AuditLog(path)
            self.assertEqual(len(reloaded), 3)
            self.assertEqual(reloaded.head, log.head)
            self.assertTrue(reloaded.verify())
            reloaded.append({"outcome": "dry_run"})
            self.assertTrue(AuditLog(path).verify())
            self.assertFalse(log.verify())  # stale in-memory view no longer matches the file

            lines = path.read_text().splitlines()
            entry = json.loads(lines[1])
            entry["action"] = "rewritten"
            lines[1] = json.dumps(entry)
            path.write_text("\n".join(lines) + "\n")
            with self.assertRaises(AuditLogError):
                AuditLog(path)

            del lines[1]
            path.write_text("\n".join(lines) + "\n")
            with self.assertRaises(AuditLogError):
                AuditLog(path)

            path.write_text("not json\n")
            with self.assertRaises(AuditLogError):
                AuditLog(path)


class AuditLogNormalisationTests(unittest.TestCase):
    def test_entry_matches_reload_and_bad_records_raise_audit_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            log = AuditLog(path)
            entry = log.append({"outcome": "denied", "x": {1: "a"}, "t": (1, 2)})
            self.assertEqual(entry["x"], {"1": "a"})
            self.assertEqual(entry["t"], [1, 2])
            self.assertEqual(AuditLog(path).entries(), log.entries())
            for bad in (object(), float("nan"), {(2,): 3}):
                with self.assertRaises(AuditLogError):
                    log.append({"outcome": "denied", "x": bad})
            self.assertEqual(len(log), 1)
            self.assertTrue(log.verify())


class PersistenceAndLineageTests(unittest.TestCase):
    def test_committed_actions_persist_and_audit_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OntologyPersistence(Path(tmp) / "ontology.json")
            audit_path = Path(tmp) / "audit.jsonl"
            engine = seeded(create_metatron_registry(store), AuditLog(audit_path))
            engine.apply(ADMIN, "close_session", object_key="s1", params={"resolved": True})
            engine.apply(ADMIN, "tag_intent", object_key="m1", params={"intent_id": "refund"})
            engine.apply(ADMIN, "close_session", object_key="s2", params={"resolved": True}, dry_run=True)

            again = create_metatron_action_engine(create_metatron_registry(store), AuditLog(audit_path))
            self.assertEqual(props(again, "BotSession", "s1")["status"], "closed")
            self.assertEqual(props(again, "Message", "m1")["intent"], "refund")
            self.assertEqual(len([l for l in again.registry.links if l["type"] == "message_has_intent"]), 1)
            self.assertEqual([e["outcome"] for e in again.audit.entries()], ["committed", "committed", "rejected"])
            self.assertTrue(again.audit.verify())

    def test_append_after_unterminated_last_line_keeps_chain_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            log = AuditLog(path)
            log.append({"outcome": "committed"})
            path.write_bytes(path.read_bytes().rstrip(b"\n"))
            reloaded = AuditLog(path)
            reloaded.append({"outcome": "committed"})
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 2)
            self.assertTrue(reloaded.verify())
            self.assertEqual(len(AuditLog(path)), 2)

    def test_stale_log_refuses_to_fork_the_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            first, second = AuditLog(path), AuditLog(path)
            first.append({"outcome": "committed", "pad": "x" * 20000})
            with self.assertRaises(AuditLogError):
                second.append({"outcome": "committed"})
            self.assertEqual(len(AuditLog(path)), 1)
            fresh = AuditLog(path)
            fresh.append({"outcome": "committed"})
            self.assertTrue(fresh.verify())

    def test_action_lineage_feeds_impact_analysis(self):
        graph = build_metatron_lineage(LineageGraph(schema=create_metatron_registry().schema, clock=FakeClock()))
        register_action_lineage(graph, metatron_action_types())
        impact = graph.impact_analysis(node_id("action", "close_session"))
        self.assertIn(node_id("metric", "resolution_rate"), impact["by_kind"]["metric"])
        self.assertIn(node_id("consumer", "agent.metatron"), impact["by_kind"]["consumer"])
        upstream = [n["id"] for n in graph.upstream(node_id("field", "Message.intent"))]
        self.assertIn(node_id("action", "tag_intent"), upstream)


class AuditLogClockTests(unittest.TestCase):
    def test_non_finite_clock_raises_audit_error_and_leaves_log_untouched(self):
        for bad in (float("nan"), float("inf"), None, "now"):
            log = AuditLog(clock=lambda bad=bad: bad)
            with self.assertRaises(AuditLogError):
                log.append({"outcome": "committed"})
            self.assertEqual(len(log), 0)


if __name__ == "__main__":
    unittest.main()
