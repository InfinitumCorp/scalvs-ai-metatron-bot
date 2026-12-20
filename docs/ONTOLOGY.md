# Ontology Design

## Overview
Databricks-style ontology registry providing a semantic layer for InfinitumCorp/scalvs-ai-metatron-bot.

## Object Types
- **BotSession**: Represents a conversation session.
- **User**: Represents a unique user.
- **Message**: An individual message in a session.
- **Intent**: Categorized intent of a message.
- **ToolCall**: Action taken by the bot.
- **KnowledgeItem**: A piece of domain knowledge.

## Link Types
- **Session-belongs_to-User**
- **Session-has-Message**
- **Message-triggered-ToolCall**

## Metrics
- **resolution rate**
- **handoff rate**
- **average turns**

## Actions
- **tag_intent**
- **escalate_to_human**
- **close_session**

## Lineage
Object-level and field/column-level lineage edges.

## Policy
RBAC/ABAC row- and column-level policies.

## Implemented so far

- `scalvs_metatron/ontology_schema.py` - `OntologySchema` registry of
  `ObjectType` (required string/integer primary key, typed `PropertyDef`s of
  `string|integer|number|boolean|timestamp|json`, tags, deprecation, version),
  `LinkType` (source/target type constraints; `one_to_one`, `one_to_many`,
  `many_to_one`, `many_to_many`) and `MetricDefinition` (one canonical
  computation per name: `count|sum|avg|min|max|ratio` with property filters).
  Every definition is validated on registration; redefining an object type with
  a different shape bumps its version, and every change is appended to
  `history`. Links and metrics cannot be silently redefined.
- `scalvs_metatron/ontology.py` - `OntologyRegistry(persistence, schema)`:
  with a schema, object writes are checked against their type (unknown or
  mistyped properties, missing required ones, duplicate or changed primary
  keys, deprecated types) and links against endpoint types and cardinality.
  Without a schema it stays untyped (legacy mode).
- `scalvs_metatron/persistence.py` - `OntologyPersistence(path)`: JSON store
  written atomically (temp file, fsync, `os.replace`); a corrupt file raises
  instead of loading as empty. There is no default path: callers choose one.
- Tests: `tests/test_ontology_schema.py` (run by `python3 -m unittest discover -s tests`).
