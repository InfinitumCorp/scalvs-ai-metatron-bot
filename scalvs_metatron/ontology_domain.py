"""The Metatron bot's own ontology: its real conversation domain.

Object types: BotSession, User, Message, Intent, ToolCall, KnowledgeItem.
Link types: session_belongs_to_user, session_has_message,
message_triggered_tool_call, message_has_intent, tool_call_used_knowledge.
Governed metrics: resolution_rate, handoff_rate, average_turns (plus
session_count and tool_call_failure_rate).

``build_metatron_schema`` is idempotent: registering it into a schema that
already holds the same definitions changes nothing and bumps no versions.
"""

from __future__ import annotations

from .ontology import OntologyRegistry
from .ontology_schema import (
    LinkType,
    MetricDefinition,
    ObjectType,
    OntologySchema,
    PropertyDef,
)
from .persistence import OntologyPersistence

SESSION_STATUSES = ("open", "closed")
MESSAGE_ROLES = ("user", "bot", "agent", "system")
TOOL_CALL_STATUSES = ("ok", "error", "timeout")

OBJECT_TYPES: tuple[ObjectType, ...] = (
    ObjectType(
        name="User",
        primary_key="user_id",
        properties=(
            PropertyDef("user_id", "string", required=True),
            PropertyDef("handle", "string"),
            PropertyDef("locale", "string"),
            PropertyDef("created_at", "timestamp"),
        ),
        description="A person talking to the bot.",
        tags=("pii", "conversation"),
    ),
    ObjectType(
        name="BotSession",
        primary_key="session_id",
        properties=(
            PropertyDef("session_id", "string", required=True),
            PropertyDef("user_id", "string", required=True),
            PropertyDef("channel", "string"),
            PropertyDef("status", "string", required=True, description="open | closed"),
            PropertyDef("resolved", "boolean", description="closed with the user's need met"),
            PropertyDef("handed_off", "boolean", description="escalated to a human"),
            PropertyDef("turns", "integer", description="user+bot message count"),
            PropertyDef("primary_intent", "string"),
            PropertyDef("close_reason", "string"),
            PropertyDef("started_at", "timestamp"),
            PropertyDef("closed_at", "timestamp"),
        ),
        description="One conversation between a user and the bot.",
        tags=("conversation",),
    ),
    ObjectType(
        name="Message",
        primary_key="message_id",
        properties=(
            PropertyDef("message_id", "string", required=True),
            PropertyDef("session_id", "string", required=True),
            PropertyDef("role", "string", required=True, description="user | bot | agent | system"),
            PropertyDef("text", "string"),
            PropertyDef("intent", "string"),
            PropertyDef("sent_at", "timestamp"),
        ),
        description="One message inside a BotSession.",
        tags=("conversation", "pii"),
    ),
    ObjectType(
        name="Intent",
        primary_key="intent_id",
        properties=(
            PropertyDef("intent_id", "string", required=True),
            PropertyDef("label", "string", required=True),
            PropertyDef("description", "string"),
        ),
        description="A governed user-intent label.",
        tags=("taxonomy",),
    ),
    ObjectType(
        name="ToolCall",
        primary_key="call_id",
        properties=(
            PropertyDef("call_id", "string", required=True),
            PropertyDef("message_id", "string", required=True),
            PropertyDef("tool_name", "string", required=True),
            PropertyDef("status", "string", required=True, description="ok | error | timeout"),
            PropertyDef("latency_ms", "number"),
            PropertyDef("called_at", "timestamp"),
        ),
        description="A tool the bot invoked while answering a message.",
        tags=("execution",),
    ),
    ObjectType(
        name="KnowledgeItem",
        primary_key="item_id",
        properties=(
            PropertyDef("item_id", "string", required=True),
            PropertyDef("title", "string", required=True),
            PropertyDef("source", "string"),
            PropertyDef("updated_at", "timestamp"),
            PropertyDef("tags", "json"),
        ),
        description="A document or fact the bot can cite.",
        tags=("knowledge",),
    ),
)

LINK_TYPES: tuple[LinkType, ...] = (
    LinkType("session_belongs_to_user", "BotSession", "User", "many_to_one",
             "Each session belongs to exactly one user."),
    LinkType("session_has_message", "BotSession", "Message", "one_to_many",
             "A session contains its messages; a message is in one session."),
    LinkType("message_triggered_tool_call", "Message", "ToolCall", "one_to_many",
             "Tool calls made while answering a message."),
    LinkType("message_has_intent", "Message", "Intent", "many_to_one",
             "The intent tagged on a message."),
    LinkType("tool_call_used_knowledge", "ToolCall", "KnowledgeItem", "many_to_many",
             "Knowledge items a tool call retrieved."),
)

METRICS: tuple[MetricDefinition, ...] = (
    MetricDefinition(
        name="resolution_rate",
        object_type="BotSession",
        aggregation="ratio",
        filter={"status": "closed"},
        numerator_filter={"resolved": True},
        description="Share of closed sessions that were resolved.",
        unit="ratio",
    ),
    MetricDefinition(
        name="handoff_rate",
        object_type="BotSession",
        aggregation="ratio",
        numerator_filter={"handed_off": True},
        description="Share of all sessions escalated to a human.",
        unit="ratio",
    ),
    MetricDefinition(
        name="average_turns",
        object_type="BotSession",
        aggregation="avg",
        property="turns",
        description="Mean number of turns per session (sessions without a turn count are skipped).",
        unit="turns",
    ),
    MetricDefinition(
        name="session_count",
        object_type="BotSession",
        aggregation="count",
        description="Number of sessions.",
        unit="sessions",
    ),
    MetricDefinition(
        name="tool_call_failure_rate",
        object_type="ToolCall",
        aggregation="ratio",
        numerator_filter={"status": "error"},
        description="Share of tool calls that returned an error.",
        unit="ratio",
    ),
)


def build_metatron_schema(schema: OntologySchema | None = None) -> OntologySchema:
    """Register the Metatron domain into ``schema`` (a new one by default)."""
    schema = schema if schema is not None else OntologySchema()
    for object_type in OBJECT_TYPES:
        schema.register_object_type(object_type)
    for link_type in LINK_TYPES:
        schema.register_link_type(link_type)
    for metric in METRICS:
        schema.register_metric(metric)
    return schema


def create_metatron_registry(persistence: OntologyPersistence | None = None) -> OntologyRegistry:
    """An OntologyRegistry bound to the Metatron schema, optionally persisted.

    A persisted store that already carries a schema keeps it; the Metatron
    definitions are merged in (unchanged definitions are no-ops).
    """
    registry = OntologyRegistry(persistence=persistence)
    registry.schema = build_metatron_schema(registry.schema)
    if persistence is not None:
        registry.save()
    return registry


# Lineage ------------------------------------------------------------------
# Upstream feed -> transform -> ontology field mappings for the bot's own
# conversation pipeline, plus the downstream consumers of its governed metrics.
LINEAGE_SOURCES: tuple[tuple[str, str], ...] = (
    ("chat.inbound_event", "Raw inbound chat events received by the bot."),
    ("chat.inbound_event.chat_id", "Chat identifier of an inbound event."),
    ("chat.inbound_event.sender_id", "Sender identifier of an inbound event."),
    ("chat.inbound_event.text", "Message text of an inbound event."),
    ("chat.inbound_event.ts", "Event timestamp."),
    ("bot.tool_log", "The bot's tool invocation log."),
    ("bot.tool_log.status", "Tool call outcome."),
    ("bot.tool_log.latency_ms", "Tool call latency."),
    ("bot.session_state", "Session state machine output (open/closed, resolution, handoff)."),
)

LINEAGE_TRANSFORMS: tuple[tuple[str, str], ...] = (
    ("ingest_chat_event", "Maps an inbound chat event to User, BotSession and Message objects."),
    ("ingest_tool_log", "Maps tool log rows to ToolCall objects."),
    ("session_state_sync", "Writes session status, resolution, handoff and turn count."),
)

# (upstream source/column, transform, ontology field)
LINEAGE_MAPPINGS: tuple[tuple[str, str, str], ...] = (
    ("chat.inbound_event.chat_id", "ingest_chat_event", "BotSession.session_id"),
    ("chat.inbound_event.sender_id", "ingest_chat_event", "User.user_id"),
    ("chat.inbound_event.sender_id", "ingest_chat_event", "BotSession.user_id"),
    ("chat.inbound_event.text", "ingest_chat_event", "Message.text"),
    ("chat.inbound_event.ts", "ingest_chat_event", "Message.sent_at"),
    ("chat.inbound_event.ts", "ingest_chat_event", "BotSession.started_at"),
    ("bot.tool_log.status", "ingest_tool_log", "ToolCall.status"),
    ("bot.tool_log.latency_ms", "ingest_tool_log", "ToolCall.latency_ms"),
    ("bot.session_state", "session_state_sync", "BotSession.status"),
    ("bot.session_state", "session_state_sync", "BotSession.resolved"),
    ("bot.session_state", "session_state_sync", "BotSession.handed_off"),
    ("bot.session_state", "session_state_sync", "BotSession.turns"),
)

# (metric, consumer, description)
LINEAGE_CONSUMERS: tuple[tuple[str, str, str], ...] = (
    ("resolution_rate", "agent.metatron", "The Metatron agent answering KPI questions."),
    ("handoff_rate", "agent.metatron", "The Metatron agent answering KPI questions."),
    ("average_turns", "agent.metatron", "The Metatron agent answering KPI questions."),
    ("resolution_rate", "report.support_kpis", "Support KPI report."),
    ("handoff_rate", "report.support_kpis", "Support KPI report."),
    ("tool_call_failure_rate", "report.tool_health", "Tool health report."),
)


def build_metatron_lineage(graph, schema: OntologySchema | None = None):
    """Seed ``graph`` (a LineageGraph) with the Metatron pipeline lineage:
    schema-derived edges plus sources, transforms and consumers. Idempotent."""
    from .ontology_lineage import derive_schema_lineage, node_id

    schema = schema if schema is not None else (graph.schema or build_metatron_schema())
    derive_schema_lineage(graph, schema)
    actor = "metatron_domain"
    for name, description in LINEAGE_SOURCES:
        graph.add_node("source", name, description=description, actor=actor, _sync=False)
        parent = name.rsplit(".", 1)[0]
        if name.count(".") >= 2 and node_id("source", parent) in graph.nodes:
            graph.add_edge(node_id("source", parent), node_id("source", name), "contains", actor=actor, _sync=False)
    for name, description in LINEAGE_TRANSFORMS:
        graph.add_node("transform", name, description=description, actor=actor, _sync=False)
    for source, transform, field_name in LINEAGE_MAPPINGS:
        src, tr, fld = node_id("source", source), node_id("transform", transform), node_id("field", field_name)
        graph.add_edge(src, tr, "feeds", actor=actor, _sync=False)
        graph.add_edge(tr, fld, "writes", actor=actor, _sync=False)
    for metric, consumer, description in LINEAGE_CONSUMERS:
        graph.add_node("consumer", consumer, description=description, actor=actor, _sync=False)
        graph.add_edge(node_id("metric", metric), node_id("consumer", consumer), "reads", actor=actor, _sync=False)
    graph._sync()
    return graph


# Governed actions -----------------------------------------------------------
def metatron_action_types():
    """tag_intent, escalate_to_human and close_session as governed Action Types."""
    from .ontology_actions import ActionParam, ActionType, LinkEdit

    return (
        ActionType(
            name="tag_intent",
            object_type="Message",
            params=(
                ActionParam("intent_id", "string", required=True,
                            description="Primary key of a governed Intent."),
            ),
            sets={"intent": "$param:intent_id"},
            link=LinkEdit("message_has_intent", "intent_id"),
            description="Tag a message with a governed intent (replaces any previous tag).",
        ),
        ActionType(
            name="escalate_to_human",
            object_type="BotSession",
            params=(
                ActionParam("reason", "string", required=True, description="Why a human is needed."),
            ),
            preconditions={"status": "open", "handed_off": {"ne": True}},
            sets={"handed_off": True, "close_reason": "$param:reason"},
            description="Hand an open session over to a human agent.",
        ),
        ActionType(
            name="close_session",
            object_type="BotSession",
            params=(
                ActionParam("resolved", "boolean", required=True,
                            description="Whether the user's need was met."),
                ActionParam("reason", "string", description="Optional close reason."),
            ),
            preconditions={"status": "open"},
            sets={"status": "closed", "resolved": "$param:resolved",
                  "close_reason": "$param:reason", "closed_at": "$now"},
            description="Close an open session and record whether it was resolved.",
        ),
    )


def metatron_policies():
    """Default deny-by-default policy set for the Metatron bot.

    - admin: every action and read.
    - bot: tag_intent and escalate_to_human; reads everything.
    - support_agent: escalate/close only sessions on their own channel
      (ABAC: BotSession.channel == principal.attributes["channel"]),
      tag_intent anywhere; reads everything except User.handle.
    - analyst: read-only, PII columns (Message.text, User.handle) masked.
    - no action may rewrite a session's owner (user_id) or channel.
    """
    from .ontology_actions import PolicyRule, PolicySet

    return PolicySet((
        PolicyRule("admin_all", roles=("admin",)),
        PolicyRule("bot_actions", roles=("bot",), actions=("tag_intent", "escalate_to_human", "read")),
        PolicyRule("agent_session_actions", roles=("support_agent",),
                   actions=("escalate_to_human", "close_session"), object_types=("BotSession",),
                   match_attributes={"channel": "channel"}),
        PolicyRule("agent_tagging", roles=("support_agent",), actions=("tag_intent",),
                   object_types=("Message",)),
        PolicyRule("agent_read", roles=("support_agent",), actions=("read",)),
        PolicyRule("agent_no_handles", effect="deny", roles=("support_agent",), actions=("read",),
                   object_types=("User",), columns=("handle",)),
        PolicyRule("analyst_read", roles=("analyst",), actions=("read",)),
        PolicyRule("analyst_pii_mask", effect="deny", roles=("analyst",), actions=("read",),
                   columns=("text", "handle")),
        PolicyRule("immutable_session_owner", effect="deny", object_types=("BotSession",),
                   actions=("escalate_to_human", "close_session", "tag_intent"),
                   columns=("user_id", "channel")),
    ))


def create_metatron_action_engine(registry=None, audit=None, policies=None):
    """An ActionEngine over the Metatron registry with the seeded actions."""
    from .ontology_actions import ActionEngine

    registry = registry if registry is not None else create_metatron_registry()
    engine = ActionEngine(registry, policies if policies is not None else metatron_policies(), audit)
    for action in metatron_action_types():
        engine.register(action)
    return engine
