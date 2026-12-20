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
