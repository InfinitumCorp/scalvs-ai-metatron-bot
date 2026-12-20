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
