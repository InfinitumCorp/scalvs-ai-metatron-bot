# Ontology - Databricks-style Unity Ontology

An ontology layer defining how data connects and how metrics are calculated.

## Object Types
- BotSession: A single interaction session.
- User: An identified user.
- Message: A message within a session.
- Intent: User intent extracted from messages.
- ToolCall: Execution of a tool.
- KnowledgeItem: Unit of knowledge.

## Link Types
- User -> BotSession: belongs_to
- BotSession -> Message: has
- Message -> ToolCall: triggered

## Metrics
- resolution_rate: Ratio of resolved sessions.
- handoff_rate: Ratio of sessions escalated to humans.
- average_turns: Average number of turns per session.

## Action Types
- tag_intent(session_id, intent_id)
- escalate_to_human(session_id)
- close_session(session_id)

## API / Agent Surface
The ontology is exposed via a registry service for semantic lookups, link traversal, and action invocation.
