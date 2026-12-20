"""Lineage and provenance graph for the ontology, with impact analysis.

Nodes are named ``<kind>:<name>``:

  ``source:telegram.update``             an upstream table / feed / API
  ``source:telegram.update.chat_id``     a column of an upstream source
  ``transform:ingest_telegram_update``   a job or function that maps data
  ``object:BotSession``                  an ontology Object Type
  ``field:BotSession.status``            a property of an Object Type
  ``metric:resolution_rate``             a governed metric
  ``consumer:agent.metatron``            a downstream agent, tool or report

Edges point downstream (``upstream -> downstream``) and the graph is kept
acyclic: an edge that would close a cycle is refused. Every node and edge
carries audit timestamps (``created_at``, ``updated_at``) and the actor that
recorded it, and every change is appended to ``events``.

Object and field nodes may be bound to an ``OntologySchema``: they must then
name a real Object Type / property. ``derive_schema_lineage`` adds the
schema's own lineage automatically (object -> field containment, the fields a
metric reads -> that metric), so impact analysis on a field lists every metric
computed from it without anyone wiring that by hand.

With an ``OntologyPersistence`` every change is saved atomically.
"""

from __future__ import annotations

import re
import time
from collections import deque
from typing import Any, Iterable

from .ontology_schema import MetricDefinition, OntologySchema, OntologySchemaError
from .persistence import OntologyPersistence

LINEAGE_FORMAT = 1
NODE_KINDS = ("source", "transform", "object", "field", "metric", "consumer", "action")
EDGE_KINDS = ("contains", "feeds", "derives", "reads", "writes")
MAX_DEPTH = 32
MAX_EVENTS = 10_000  # oldest events are trimmed beyond this so the file stays bounded

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]{0,199}$")


class LineageError(OntologySchemaError):
    """A lineage node or edge is invalid (unknown node, bad name, cycle...)."""


def node_id(kind: str, name: str) -> str:
    if kind not in NODE_KINDS:
        raise LineageError(f"node kind must be one of {', '.join(NODE_KINDS)}: {kind!r}")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise LineageError(f"invalid lineage node name {name!r}")
    return f"{kind}:{name}"


def split_node_id(nid: Any) -> tuple[str, str]:
    if not isinstance(nid, str) or ":" not in nid:
        raise LineageError(f"lineage node id must look like kind:name, got {nid!r}")
    kind, name = nid.split(":", 1)
    node_id(kind, name)  # validates
    return kind, name


def _check_actor(actor: Any) -> str:
    if not isinstance(actor, str) or not actor.strip() or len(actor) > 200:
        raise LineageError("actor must be a non-empty string (max 200 chars)")
    return actor


class LineageGraph:
    def __init__(
        self,
        persistence: OntologyPersistence | None = None,
        schema: OntologySchema | None = None,
        clock=time.time,
    ):
        self.persistence = persistence
        self.schema = schema
        self._clock = clock
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str], dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        if persistence is not None:
            self._load(persistence.load())

    # Persistence ----------------------------------------------------------
    def _load(self, data: dict[str, Any]) -> None:
        if not data:
            return
        if data.get("format") != LINEAGE_FORMAT:
            raise LineageError("unsupported lineage store format")
        try:
            for raw in data.get("nodes", []):
                split_node_id(raw["id"])
                self.nodes[raw["id"]] = dict(raw)
            for raw in data.get("edges", []):
                up, down = raw["upstream"], raw["downstream"]
                if up not in self.nodes or down not in self.nodes:
                    raise LineageError(f"edge {up} -> {down} references an unknown node")
                if raw.get("kind") not in EDGE_KINDS:
                    raise LineageError(f"edge {up} -> {down} has unknown kind {raw.get('kind')!r}")
                self.edges[(up, down)] = dict(raw)
            self.events = [dict(e) for e in data.get("events", [])]
        except (TypeError, KeyError, AttributeError) as exc:
            raise LineageError(f"malformed lineage store: {exc}") from None
        if self._has_cycle():
            raise LineageError("lineage store contains a cycle")

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": LINEAGE_FORMAT,
            "nodes": [dict(n) for n in self.nodes.values()],
            "edges": [dict(e) for e in self.edges.values()],
            "events": [dict(e) for e in self.events],
        }

    def _sync(self) -> None:
        if self.persistence is not None:
            self.persistence.save(self.to_dict())

    def _event(self, event: str, actor: str, **detail: Any) -> None:
        self.events.append({"at": self._clock(), "event": event, "actor": actor, **detail})
        if len(self.events) > MAX_EVENTS:
            del self.events[: len(self.events) - MAX_EVENTS]

    # Nodes ------------------------------------------------------------------
    def _check_schema_binding(self, kind: str, name: str) -> None:
        if self.schema is None:
            return
        if kind == "object":
            self.schema.require_object_type(name)
        elif kind == "field":
            obj, _, prop = name.partition(".")
            ot = self.schema.require_object_type(obj)
            if not prop or ot.property(prop) is None:
                raise LineageError(f"unknown field {name!r}")
        elif kind == "metric":
            self.schema.require_metric(name)

    def add_node(
        self,
        kind: str,
        name: str,
        *,
        description: str = "",
        tags: Iterable[str] = (),
        actor: str = "system",
        _sync: bool = True,
    ) -> str:
        nid = node_id(kind, name)
        _check_actor(actor)
        if kind == "field" and "." not in name:
            raise LineageError(f"field node name must be Object.property, got {name!r}")
        self._check_schema_binding(kind, name)
        if not isinstance(description, str):
            raise LineageError("description must be a string")
        tags = sorted({str(t) for t in tags})
        now = self._clock()
        node = self.nodes.get(nid)
        if node is None:
            self.nodes[nid] = {
                "id": nid,
                "kind": kind,
                "name": name,
                "description": description,
                "tags": tags,
                "created_at": now,
                "updated_at": now,
                "recorded_by": actor,
            }
            self._event("node_added", actor, node=nid)
        elif (description and description != node["description"]) or (tags and tags != node["tags"]):
            node["description"] = description or node["description"]
            node["tags"] = tags or node["tags"]
            node["updated_at"] = now
            self._event("node_updated", actor, node=nid)
        else:
            return nid
        if _sync:
            self._sync()
        return nid

    def require_node(self, nid: Any) -> dict[str, Any]:
        split_node_id(nid)
        try:
            return self.nodes[nid]
        except KeyError:
            raise LineageError(f"unknown lineage node {nid!r}") from None

    # Edges ------------------------------------------------------------------
    def add_edge(
        self,
        upstream: str,
        downstream: str,
        kind: str = "feeds",
        *,
        transform: str | None = None,
        actor: str = "system",
        _sync: bool = True,
    ) -> dict[str, Any]:
        """Record that ``downstream`` depends on ``upstream``.

        Idempotent: re-recording the same edge only refreshes ``updated_at``.
        """
        self.require_node(upstream)
        self.require_node(downstream)
        _check_actor(actor)
        if kind not in EDGE_KINDS:
            raise LineageError(f"edge kind must be one of {', '.join(EDGE_KINDS)}: {kind!r}")
        if transform is not None:
            if split_node_id(transform)[0] != "transform":
                raise LineageError("transform must be a transform:* node")
            self.require_node(transform)
        if upstream == downstream:
            raise LineageError("a lineage node cannot depend on itself")
        if self._reaches(downstream, upstream):
            raise LineageError(f"edge {upstream} -> {downstream} would create a cycle")
        now = self._clock()
        key = (upstream, downstream)
        edge = self.edges.get(key)
        if edge is None:
            edge = {
                "upstream": upstream,
                "downstream": downstream,
                "kind": kind,
                "transform": transform,
                "created_at": now,
                "updated_at": now,
                "recorded_by": actor,
            }
            self.edges[key] = edge
            self._event("edge_added", actor, upstream=upstream, downstream=downstream, kind=kind)
        else:
            if edge["kind"] != kind or edge["transform"] != transform:
                edge["kind"], edge["transform"] = kind, transform
                self._event("edge_updated", actor, upstream=upstream, downstream=downstream, kind=kind)
            edge["updated_at"] = now
        if _sync:
            self._sync()
        return dict(edge)

    def remove_edge(self, upstream: str, downstream: str, *, actor: str = "system") -> None:
        _check_actor(actor)
        if self.edges.pop((upstream, downstream), None) is None:
            raise LineageError(f"no lineage edge {upstream} -> {downstream}")
        self._event("edge_removed", actor, upstream=upstream, downstream=downstream)
        self._sync()

    def _children(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for up, down in self.edges:
            out.setdefault(up, []).append(down)
        return out

    def _parents(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for up, down in self.edges:
            out.setdefault(down, []).append(up)
        return out

    def _reaches(self, start: str, goal: str) -> bool:
        children = self._children()
        seen = {start}
        stack = [start]
        while stack:
            cur = stack.pop()
            if cur == goal:
                return True
            for nxt in children.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    def _has_cycle(self) -> bool:
        children = self._children()
        indeg = {n: 0 for n in self.nodes}
        for _, down in self.edges:
            indeg[down] += 1
        queue = deque(n for n, d in indeg.items() if d == 0)
        visited = 0
        while queue:
            cur = queue.popleft()
            visited += 1
            for nxt in children.get(cur, ()):
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    queue.append(nxt)
        return visited != len(self.nodes)

    # Queries ----------------------------------------------------------------
    def _walk(self, start: str, adjacency: dict[str, list[str]], max_depth: int) -> list[dict[str, Any]]:
        self.require_node(start)
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 1 <= max_depth <= MAX_DEPTH:
            raise LineageError(f"max_depth must be an integer between 1 and {MAX_DEPTH}")
        found: dict[str, dict[str, Any]] = {}
        queue = deque([(start, 0, [start])])
        while queue:
            cur, depth, path = queue.popleft()
            if depth == max_depth:
                continue
            for nxt in sorted(adjacency.get(cur, ())):
                if nxt in found or nxt == start:
                    continue
                node = self.nodes[nxt]
                found[nxt] = {
                    "id": nxt,
                    "kind": node["kind"],
                    "name": node["name"],
                    "depth": depth + 1,
                    "path": path + [nxt],
                }
                queue.append((nxt, depth + 1, path + [nxt]))
        return sorted(found.values(), key=lambda n: (n["depth"], n["id"]))

    def upstream(self, nid: str, max_depth: int = MAX_DEPTH) -> list[dict[str, Any]]:
        """Everything ``nid`` depends on, nearest first (provenance)."""
        return self._walk(nid, self._parents(), max_depth)

    def downstream(self, nid: str, max_depth: int = MAX_DEPTH) -> list[dict[str, Any]]:
        """Everything that depends on ``nid``, nearest first."""
        return self._walk(nid, self._children(), max_depth)

    def impact_analysis(self, nid: str, max_depth: int = MAX_DEPTH) -> dict[str, Any]:
        """What breaks or changes if ``nid`` changes: every downstream node,
        grouped by kind, with the shortest dependency path to each."""
        affected = self.downstream(nid, max_depth)
        by_kind: dict[str, list[str]] = {kind: [] for kind in NODE_KINDS}
        for item in affected:
            by_kind[item["kind"]].append(item["id"])
        return {
            "node": nid,
            "affected_count": len(affected),
            "affected": affected,
            "by_kind": {k: v for k, v in by_kind.items() if v},
            "metrics": by_kind["metric"],
            "consumers": by_kind["consumer"],
        }

    def edges_of(self, nid: str) -> dict[str, list[dict[str, Any]]]:
        self.require_node(nid)
        return {
            "upstream": [dict(e) for (u, d), e in self.edges.items() if d == nid],
            "downstream": [dict(e) for (u, d), e in self.edges.items() if u == nid],
        }


# Schema-derived lineage -----------------------------------------------------
def metric_fields(metric: MetricDefinition) -> list[str]:
    """Properties a metric's canonical computation reads, sorted."""
    names = set(metric.filter) | set(metric.numerator_filter)
    if metric.property:
        names.add(metric.property)
    return sorted(names)


def derive_schema_lineage(graph: LineageGraph, schema: OntologySchema, *, actor: str = "schema") -> LineageGraph:
    """Add object -> field containment and field/object -> metric derivation
    edges for every definition in ``schema``. Idempotent."""
    for ot in schema.object_types.values():
        obj = graph.add_node("object", ot.name, description=ot.description, tags=ot.tags, actor=actor, _sync=False)
        for prop in ot.properties:
            fld = graph.add_node(
                "field", f"{ot.name}.{prop.name}", description=prop.description, actor=actor, _sync=False
            )
            graph.add_edge(obj, fld, "contains", actor=actor, _sync=False)
    for metric in schema.metrics.values():
        met = graph.add_node("metric", metric.name, description=metric.description, actor=actor, _sync=False)
        graph.add_edge(node_id("object", metric.object_type), met, "derives", actor=actor, _sync=False)
        for prop in metric_fields(metric):
            graph.add_edge(node_id("field", f"{metric.object_type}.{prop}"), met, "derives", actor=actor, _sync=False)
    graph._sync()
    return graph
