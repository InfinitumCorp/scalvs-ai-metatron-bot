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
- **tag_intent** (Message; sets `intent`, re-points `message_has_intent`)
- **escalate_to_human** (BotSession; requires `status=open`, not already handed off)
- **close_session** (BotSession; requires `status=open`; sets status, resolved, close_reason, closed_at)

Governed through `ontology_actions.py`; see "Governed actions" below.

## Lineage
Object-level and field/column-level lineage edges from upstream sources
through transforms to ontology objects/fields, governed metrics and their
downstream consumers, with impact analysis. See `ontology_lineage.py` below.

## Policy
RBAC/ABAC row- and column-level policies (`PolicySet` in `ontology_actions.py`):
deny by default, any matching deny wins, allows grant columns.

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
- `scalvs_metatron/ontology_metrics.py` - governed metric evaluation and
  typed search. `evaluate_metric(registry, name, where=None, group_by=None)`
  always uses the metric's single canonical definition; `group_by` takes one
  property or a list and returns `[{"group": {...}, "value": v}]` rows in a
  stable order (null groups last). Ratio = objects passing `filter` (+ caller
  `where`) that also pass `numerator_filter`, divided by those passing
  `filter`; an empty denominator gives `null`, never 0. Matching is
  type-strict for booleans (`true` never equals `1`). `search_objects` returns
  matching objects in registration order with an optional `limit`;
  `describe_metric` returns the definition so an agent can explain a number.
  Metric filter values are type-checked against the property at registration.
- `scalvs_metatron/ontology_domain.py` - this product's own domain:
  object types `User`, `BotSession`, `Message`, `Intent`, `ToolCall`,
  `KnowledgeItem`; links `session_belongs_to_user` (many_to_one),
  `session_has_message` (one_to_many), `message_triggered_tool_call`
  (one_to_many), `message_has_intent` (many_to_one), `tool_call_used_knowledge`
  (many_to_many); metrics `resolution_rate` (resolved / closed sessions),
  `handoff_rate` (handed_off / all sessions), `average_turns`,
  `session_count`, `tool_call_failure_rate`. `create_metatron_registry(persistence)`
  builds an idempotent, optionally persisted registry with that schema.
- Tests: `tests/test_ontology_metrics.py`.
- `scalvs_metatron/ontology_traversal.py` - link traversal over the live
  link list (adjacency is rebuilt per call, so results always match the
  store). `direction` is `out` (source -> target), `in` (target -> source) or
  `both`; `link_types` restricts which links are followed (unknown names are
  rejected when a schema is present).
  - `neighbours(registry, id, link_types=None, direction="both", object_type=None)`
    - one hop, rows `{link_type, direction, object: {id, type, properties}}`
    (copies, so callers cannot mutate the store).
  - `expand(registry, id, max_depth=2, ...)` - breadth-first reachability;
    each object appears once at its shortest depth with the `via` id it was
    reached from.
  - `find_paths(registry, source, target, max_depth=4, ..., limit=100)` -
    cycle-free paths, shortest first, as hop lists
    `{from, link_type, direction, to}`; `shortest_path(...)` returns the
    first one or `null`.
  - Limits: `max_depth` 1..8, `limit` 1..1000, and a 200,000 partial-path
    exploration budget, so an agent query on a dense graph fails with a clear
    error instead of exhausting memory.
  - Example: "which knowledge items did user u1's sessions use?" is
    `find_paths(r, user_id, item_id)` -> `session_belongs_to_user`(in) ->
    `session_has_message` -> `message_triggered_tool_call` ->
    `tool_call_used_knowledge`.
- Tests: `tests/test_ontology_traversal.py`.
- `scalvs_metatron/ontology_lineage.py` - `LineageGraph(persistence, schema)`:
  a provenance DAG. Node ids are `kind:name` with kinds `source` (feed or
  column, e.g. `source:bot.tool_log.status`), `transform`, `object`,
  `field` (`field:BotSession.status`), `metric`, `consumer` (agent/report) and
  `action`. Edges point downstream with a kind (`contains`, `feeds`,
  `derives`, `reads`, `writes`) and optional `transform` node. Every node and
  edge records `created_at`, `updated_at` and `recorded_by`; every change is
  appended to `events` (bounded to 10,000). Edges that would form a cycle,
  self-edges and unknown nodes are refused; with a schema, `object`/`field`/
  `metric` nodes must name real definitions.
  - `upstream(id, max_depth=32)` (provenance) and `downstream(id, ...)`:
    each node once at its shortest depth with the dependency `path`.
  - `impact_analysis(id)`: every downstream node grouped `by_kind`, plus the
    affected `metrics` and `consumers` - e.g. changing
    `source:bot.session_state` affects `resolution_rate`, `handoff_rate`,
    `average_turns`, `agent.metatron` and `report.support_kpis`.
  - `derive_schema_lineage(graph, schema)`: adds object -> field
    containment and field/object -> metric edges from each metric's
    canonical definition (`metric_fields`), so field impact on metrics is
    never hand-wired. Idempotent.
  - `build_metatron_lineage(graph)` in `ontology_domain.py` seeds the bot's
    pipeline: chat inbound events, tool log and session state ->
    `ingest_chat_event` / `ingest_tool_log` / `session_state_sync` -> fields,
    and metric consumers. Idempotent.
  - Persisted with `OntologyPersistence` (atomic JSON); corrupt stores
    (bad format, dangling or unknown-kind edges, cycles) raise `LineageError`.
  - Extend it by calling `add_node`/`add_edge` for new feeds, transforms and
    consumers; schema-derived edges come from `derive_schema_lineage`.
- Tests: `tests/test_ontology_lineage.py`.
- `scalvs_metatron/ontology_actions.py` - governed actions.
  - `ActionType(name, object_type, params, preconditions, sets, link)`:
    typed `ActionParam`s (schema property types, `choices`, max length 4096),
    preconditions per property (`value`, or `{"eq"|"ne"|"in"|"not_in": v}`),
    `sets` with literals or `$param:<name>`, `$now`, `$principal` (an omitted
    optional parameter leaves the property unchanged), and an optional
    `LinkEdit(link_type, key_param)` that links the target to the object whose
    primary key is that parameter (replacing the old target on
    single-target links). Definitions are validated on registration (unknown
    properties/params, type mismatches, setting the primary key, no-op
    actions); `tool_descriptor()` returns an MCP-style
    `{name: "ontology.<action>", description, input_schema}`.
  - `PolicySet([PolicyRule(...)])`: `roles`, `actions` (the pseudo-action
    `read` governs reads), `object_types`, `row_filter` (row-level: object
    property equals value), `match_attributes` (ABAC: object property must
    equal a principal attribute, e.g. `BotSession.channel ==
    principal.attributes["channel"]`), `columns` (column-level: granted by
    allow rules, forbidden by deny rules; a column-less deny hides/denies the
    whole row). `read_object` masks columns and hides rows on reads.
  - `ActionEngine(registry, policies, audit).apply(principal, action,
    object_id=|object_key=, params, dry_run=False)`: resolve target ->
    validate params -> policy check (before preconditions, so a denied caller
    learns nothing about object state) -> preconditions -> plan (before/after
    per property, link removals/additions, merged record validated against the
    schema) -> commit unless `dry_run`. Returns `ActionResult` with
    `outcome` `committed|dry_run|denied|rejected`, `reason`, `changes`,
    `link_changes`, `audit_hash`. `describe()` lists tool descriptors;
    `read(principal, object_type, limit)` returns column-masked rows.
  - `AuditLog(path=None)`: append-only, SHA-256 hash-chained (`seq`,
    `at`, `prev_hash`, `hash`; genesis = 64 zeros), optionally persisted as
    JSONL with fsync per entry. No update/delete API; `entries()` returns deep
    copies; every outcome (including denials, rejections and dry runs) is
    logged. Loading a modified, reordered or truncated-in-the-middle file
    raises `AuditLogError`; `verify()` checks memory and file.
  - `register_action_lineage(graph, actions)` adds `action:<name> -writes->
    field:<Type.prop>` edges, so `impact_analysis("action:close_session")`
    shows `resolution_rate` and its consumers.
  - Domain (`ontology_domain.py`): `metatron_action_types()`,
    `metatron_policies()` (admin: all; bot: tag_intent, escalate, read;
    support_agent: escalate/close only on own channel, tag anywhere, reads
    without `User.handle`; analyst: read-only with `Message.text` and
    `User.handle` masked; nobody may write a session's `user_id`/`channel`
    through an action), `create_metatron_action_engine(registry, audit)`.
  - Extend: declare a new `ActionType`, `engine.register(...)` it, add a
    `PolicyRule` granting it (nothing is allowed by default), and call
    `register_action_lineage` so impact analysis covers it.
- Tests: `tests/test_ontology_actions.py`.
- `scalvs_metatron/ontology_api.py` - the agent-facing surface over one
  registry, policy set, lineage graph and audit log. Three equivalent views:
  - **REST-style dispatch.** `OntologyService.handle(principal, method, path,
    body=None, query=None) -> (status, body)`. Bodies are `{"ok": true, ...}`
    on success and `{"ok": false, "error": {"code", "message"}}` on failure.
    Routes:

    | Method | Path | Purpose |
    | --- | --- | --- |
    | GET | `/ontology/schema` | Object types, link types and metric definitions visible to the caller |
    | GET | `/ontology/objects/<type>?where=<json>&limit=<n>` | Filtered, policy-masked search |
    | GET | `/ontology/objects/<type>/<object_id or primary key>` | One masked object |
    | GET | `/ontology/metrics` | Governed metrics the caller may read |
    | GET | `/ontology/metrics/<name>?where=<json>&group_by=<a,b>` | Evaluate a metric (value, or `rows` with `group_by`) |
    | GET | `/ontology/lineage/<kind>:<name>?view=impact\|upstream\|downstream\|edges&max_depth=<n>` | Lineage and impact analysis |
    | GET | `/ontology/graph/neighbours/<object_id>?link_types=a,b&direction=both\|out\|in&object_type=<type>` | One-hop neighbours |
    | GET | `/ontology/graph/expand/<object_id>?max_depth=<n>&link_types=&direction=` | Bounded BFS reachability |
    | GET | `/ontology/graph/paths/<source_id>/<target_id>?max_depth=<n>&limit=<n>&link_types=&direction=` | Cycle-free paths, shortest first |
    | GET | `/ontology/tools` | MCP-style tool descriptors |
    | POST | `/ontology/tools/<tool_name>` | Call a tool (body = its arguments) |
    | POST | `/ontology/actions/<action_name>` | Run a governed action |
    | GET | `/ontology/audit?outcome=&action=&principal=&limit=<n>` | Audit entries (admin role only) |

    Status codes: 200 committed/dry_run/read, 400 rejected or invalid
    arguments, 401 unauthenticated (HTTP adapter), 403 policy denial, 404
    unknown route/type/object/node/metric, 405 wrong method, 413 body too
    large. Action bodies are `{"object_id" | "object_key", "params": {...},
    "dry_run": bool}` and answer `{"ok": <result.ok>, "result":
    ActionResult.to_dict()}`; denials answer 403 and rejected actions 400
    (including precondition failures and unknown actions). Query values that
    are lists may be given comma-separated or as a JSON array; `where` is a
    JSON object of property equals-value filters.
  - **Governance on reads.** Every read route runs through the same
    `PolicySet`: rows hidden by policy are dropped from searches and
    traversal results (and answer 404 on direct lookup so their existence is
    not disclosed); columns the caller may not see are stripped before
    results leave the service; a `where` on a masked column matches nothing
    rather than revealing hidden values. Traversal (`neighbours`, `expand`,
    `find_paths`) runs over a policy-filtered view of the graph, so paths
    never route through hidden objects and hidden ids never appear as `via`
    hops. Schema metadata, metric listings and tool descriptors are filtered
    to the types the caller can read; guests get 403. The audit log requires
    the `admin` role.
  - **MCP-style tools.** `describe_tools()` returns sorted descriptors
    `{name, description, input_schema}`: `ontology.describe_schema`,
    `ontology.search_objects`, `ontology.get_object`, `ontology.list_metrics`,
    `ontology.evaluate_metric`, `ontology.neighbours`, `ontology.expand`,
    `ontology.find_paths`, `ontology.impact_analysis`, `ontology.audit_log`,
    plus one `ontology.<action>` per registered Action Type (its parameters
    are top-level arguments next to `object_id` / `object_key` / `dry_run`).
    `call_tool(principal, name, arguments) -> (status, body)` runs one with
    the same validation, policy checks, dry-run and audit trail as the REST
    routes; unknown tools/arguments answer 404/400.
  - **HTTP adapter.** `make_handler(service, authenticate, max_body=1 MiB)`
    returns a stdlib `BaseHTTPRequestHandler`; `make_http_server(...,
    host="127.0.0.1", port=0)` / `serve(...)` wrap it in a threaded server.
    `authenticate(headers)` maps request headers (lower-cased names) to a
    `Principal`; returning anything else, or raising, is a 401. There is no
    built-in header-trusting auth: the deployer supplies authentication.
    Request bodies are capped (413 beyond the limit), invalid JSON is 400,
    request lines and bodies are not logged, and the default bind address is
    loopback only.
  - **Wiring.** `create_metatron_service(store_path=None, audit_path=None,
    lineage_path=None, policies=None)` builds the Metatron domain (schema,
    seeded actions and policies, seeded lineage plus action lineage),
    optionally file-backed by the atomic JSON store and the JSONL audit log.
    `OntologyService(registry, engine, lineage)` works with any registry that
    has a schema; the engine must act on the same registry.
  - **Extend:** declare an Object Type / Link Type / Metric in the schema,
    seed it with `registry.register_object` / `register_link`, add an
    `ActionType` + `PolicyRule` for governed writes, and it is immediately
    visible through the REST routes and the tool descriptors. New read tools
    are one entry in `_READ_TOOLS` plus a payload method.
- Tests: `tests/test_ontology_api.py` (routes, governance/masking, traversal
  filtering, metrics, lineage, actions, tools, audit, persistence round trip
  and the HTTP adapter over a real loopback socket).

## CLI

`python -m scalvs_metatron ontology [--store F] [--audit F] [--lineage F]` reads JSON Lines from stdin (or `--input FILE`).
Each line: `{"principal": {"id", "roles", "attributes"}, "tool": "ontology.search_objects", "arguments": {...}}` or `{"principal": ..., "method": "GET", "path": "/ontology/schema"}`.
Each result line: `{"status": <http-style code>, "body": {...}}`. Bad lines are reported on stderr (exit 1); the rest still run. `--tools` prints the MCP-style descriptors.
