"""Agent-facing query and action surface for the ontology.

:class:`OntologyService` is the single entry point AI agents and HTTP clients
use to read and change the ontology. It exposes three equivalent surfaces over
the same registry, policy set and audit log:

* REST-style dispatch -- :meth:`OntologyService.handle` takes a principal, an
  HTTP method, a path, an optional JSON body and query parameters and returns
  ``(status, body)``. Bodies are ``{"ok": true, ...}`` or
  ``{"ok": false, "error": {"code", "message"}}``.
* MCP-style tools -- :meth:`OntologyService.describe_tools` lists tool
  descriptors (name, description, JSON input schema) for reads, metric
  queries, link traversal, lineage and every registered governed action;
  :meth:`OntologyService.call_tool` runs one.
* An HTTP adapter -- :func:`make_handler` / :func:`make_http_server` wrap the
  dispatcher in a stdlib ``ThreadingHTTPServer``. Authentication is a
  callback the caller supplies (headers -> :class:`Principal`); there is no
  built-in header-trusting auth and the default bind address is loopback.

Routes::

  GET  /ontology/schema
  GET  /ontology/objects/<type>?where=<json>&limit=<n>
  GET  /ontology/objects/<type>/<object_id or primary key>
  GET  /ontology/metrics
  GET  /ontology/metrics/<name>?where=<json>&group_by=<a,b>
  GET  /ontology/lineage/<kind>:<name>?view=impact|upstream|downstream|edges&max_depth=<n>
  GET  /ontology/graph/neighbours/<object_id>?link_types=a,b&direction=both&object_type=<type>
  GET  /ontology/graph/expand/<object_id>?max_depth=<n>&link_types=a,b&direction=both
  GET  /ontology/graph/paths/<source_id>/<target_id>?max_depth=<n>&limit=<n>&link_types=a,b&direction=both
  GET  /ontology/tools
  POST /ontology/tools/<tool_name>      (body = tool arguments)
  POST /ontology/actions/<action_name>  (body = {"object_id"|"object_key", "params", "dry_run"})
  GET  /ontology/audit?outcome=&action=&principal=&limit=<n>   (admin only)

Reads are governed: a principal only sees object types, rows and columns its
policy grants, traversal and path results are filtered the same way, and an
object hidden by policy answers 404 so its existence is not disclosed.
Metrics, schema metadata and tool listings require a read grant on the type
they describe. Actions run through the full ``ActionEngine`` pipeline
(parameter validation, policy, pre-conditions, dry-run, audit log).
"""

from __future__ import annotations

import copy
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, unquote, urlsplit

from .ontology import OntologyRegistry
from .ontology_actions import (
    ActionEngine,
    AuditLog,
    PolicySet,
    Principal,
    _strict_equal,
    register_action_lineage,
)
from .ontology_lineage import MAX_DEPTH as MAX_LINEAGE_DEPTH
from .ontology_lineage import LineageError, LineageGraph
from .ontology_metrics import describe_metric, evaluate_metric
from .ontology_schema import OntologySchemaError, PropertyDef
from .ontology_traversal import MAX_DEPTH as MAX_GRAPH_DEPTH
from .ontology_traversal import MAX_PATHS
from .ontology_traversal import expand, find_paths, neighbours
from .persistence import OntologyPersistence

MAX_LIMIT = 10_000
DEFAULT_LIMIT = 100
MAX_BODY_BYTES = 1 << 20
LINEAGE_VIEWS = ("impact", "upstream", "downstream", "edges")

ROUTES: tuple[tuple[str, str, str], ...] = (
    ("GET", r"/ontology/schema", "_route_schema"),
    ("GET", r"/ontology/objects/(?P<type>[^/]+)", "_route_search"),
    ("GET", r"/ontology/objects/(?P<type>[^/]+)/(?P<oid>[^/]+)", "_route_object"),
    ("GET", r"/ontology/metrics", "_route_metrics"),
    ("GET", r"/ontology/metrics/(?P<name>[^/]+)", "_route_metric"),
    ("GET", r"/ontology/lineage/(?P<nid>[^/]+)", "_route_lineage"),
    ("GET", r"/ontology/graph/neighbours/(?P<oid>[^/]+)", "_route_neighbours"),
    ("GET", r"/ontology/graph/expand/(?P<oid>[^/]+)", "_route_expand"),
    ("GET", r"/ontology/graph/paths/(?P<source>[^/]+)/(?P<target>[^/]+)", "_route_paths"),
    ("GET", r"/ontology/tools", "_route_tools"),
    ("POST", r"/ontology/tools/(?P<name>[^/]+)", "_route_tool_call"),
    ("POST", r"/ontology/actions/(?P<name>[^/]+)", "_route_action"),
    ("GET", r"/ontology/audit", "_route_audit"),
)


class ApiError(Exception):
    """A request failed with an HTTP status and a stable error code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _error_body(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


# Argument parsing ------------------------------------------------------------
def _q(query: Mapping[str, Any] | None, key: str) -> Any:
    """First value of a query parameter (values may be str or list[str])."""
    if not query:
        return None
    value = query.get(key)
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _parse_int(value: Any, name: str, *, minimum: int, maximum: int, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"-?[0-9]+", text):
            raise ApiError(400, "invalid_argument", f"{name} must be an integer")
        value = int(text)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, "invalid_argument", f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ApiError(400, "invalid_argument", f"{name} must be between {minimum} and {maximum}")
    return value


def _parse_where(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ApiError(400, "invalid_argument", "where must be a JSON object") from None
    if not isinstance(value, Mapping):
        raise ApiError(400, "invalid_argument", "where must be a JSON object")
    return dict(value)


def _parse_list(value: Any, name: str) -> list[str] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except ValueError:
                raise ApiError(
                    400, "invalid_argument", f"{name} must be a JSON array or a comma-separated list"
                ) from None
        else:
            value = [part.strip() for part in text.split(",") if part.strip()]
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
        raise ApiError(400, "invalid_argument", f"{name} must be a list of non-empty strings")
    return list(value) or None


def _parse_direction(value: Any) -> str:
    if value is None:
        return "both"
    if value not in ("out", "in", "both"):
        raise ApiError(400, "invalid_argument", "direction must be one of out, in, both")
    return value


# Tool descriptors ------------------------------------------------------------
_WHERE_SCHEMA = {
    "type": "object",
    "description": 'Property equals-value filter, e.g. {"status": "open"}.',
    "additionalProperties": True,
}
_LINK_TYPES_SCHEMA = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Restrict traversal to these link types.",
}
_DIRECTION_SCHEMA = {"type": "string", "enum": ["out", "in", "both"], "default": "both"}

_READ_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "ontology.describe_schema",
        "description": "Object types, link types and governed metric definitions visible to the caller.",
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "ontology.search_objects",
        "description": "Filtered search over one Object Type; returns policy-masked objects.",
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type": {"type": "string", "description": "Object Type name, e.g. BotSession."},
                "where": _WHERE_SCHEMA,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
            },
            "required": ["object_type"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.get_object",
        "description": "One policy-masked object by Object Type and primary key.",
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type": {"type": "string"},
                "key": {"description": "Primary key of the object."},
            },
            "required": ["object_type", "key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.list_metrics",
        "description": "List governed metrics and their canonical definitions.",
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "ontology.evaluate_metric",
        "description": "Evaluate a governed metric, optionally grouped by one or more properties.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Metric name, e.g. resolution_rate."},
                "where": _WHERE_SCHEMA,
                "group_by": {
                    "description": "A property name or a list of property names to group by.",
                    "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.neighbours",
        "description": "Objects one link away from an object, policy-masked.",
        "input_schema": {
            "type": "object",
            "properties": {
                "object_id": {"type": "string"},
                "link_types": _LINK_TYPES_SCHEMA,
                "direction": _DIRECTION_SCHEMA,
                "object_type": {"type": "string", "description": "Keep only neighbours of this type."},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.expand",
        "description": "Every object reachable from an object within max_depth hops, policy-masked.",
        "input_schema": {
            "type": "object",
            "properties": {
                "object_id": {"type": "string"},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": MAX_GRAPH_DEPTH, "default": 2},
                "link_types": _LINK_TYPES_SCHEMA,
                "direction": _DIRECTION_SCHEMA,
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.find_paths",
        "description": "Cycle-free paths between two objects, shortest first, policy-masked.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "target_id": {"type": "string"},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": MAX_GRAPH_DEPTH, "default": 4},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PATHS, "default": 100},
                "link_types": _LINK_TYPES_SCHEMA,
                "direction": _DIRECTION_SCHEMA,
            },
            "required": ["source_id", "target_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.impact_analysis",
        "description": "Lineage view of a node (kind:name): downstream impact, upstream provenance, or its edges.",
        "input_schema": {
            "type": "object",
            "properties": {
                "node": {"type": "string", "description": "Lineage node id, e.g. field:BotSession.status."},
                "view": {"type": "string", "enum": list(LINEAGE_VIEWS), "default": "impact"},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": MAX_LINEAGE_DEPTH},
            },
            "required": ["node"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ontology.audit_log",
        "description": "Hash-chained audit log entries (admin role only).",
        "input_schema": {
            "type": "object",
            "properties": {
                "outcome": {"type": "string", "enum": ["committed", "dry_run", "denied", "rejected"]},
                "action": {"type": "string"},
                "principal": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": DEFAULT_LIMIT},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
)


class OntologyService:
    """Governed read/query/action surface over one ontology registry."""

    def __init__(
        self,
        registry: OntologyRegistry,
        engine: ActionEngine | None = None,
        lineage: LineageGraph | None = None,
    ):
        if registry.schema is None:
            raise ValueError("OntologyService needs a registry with an ontology schema")
        self.registry = registry
        self.engine = engine if engine is not None else ActionEngine(registry, PolicySet())
        if self.engine.registry is not registry:
            raise ValueError("the action engine must act on the same registry")
        self.lineage = lineage
        self._lock = threading.RLock()
        self._routes = tuple(
            (method, re.compile(pattern), getattr(self, attr)) for method, pattern, attr in ROUTES
        )

    # Dispatch ---------------------------------------------------------------
    def handle(
        self,
        principal: Principal,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Dispatch one REST-style request; returns ``(status, body)``."""
        if not isinstance(principal, Principal):
            raise TypeError("principal must be a Principal")
        if not isinstance(method, str) or not isinstance(path, str):
            raise TypeError("method and path must be strings")
        method = method.upper()
        if "?" in path:
            path, _, raw_query = path.partition("?")
            parsed = parse_qs(raw_query, keep_blank_values=True)
            if query:
                parsed.update(query)
            query = parsed
        if not path.startswith("/"):
            path = "/" + path
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        if body is not None and not isinstance(body, Mapping):
            return 400, _error_body("invalid_body", "request body must be a JSON object")
        payload = dict(body) if body is not None else {}
        with self._lock:
            path_matched = False
            for route_method, regex, route in self._routes:
                match = regex.fullmatch(path)
                if match is None:
                    continue
                path_matched = True
                if route_method != method:
                    continue
                try:
                    return route(principal, match, query or {}, payload)
                except ApiError as exc:
                    return exc.status, _error_body(exc.code, exc.message)
                except (OntologySchemaError, LineageError) as exc:
                    return 400, _error_body("validation_error", str(exc))
                except ValueError as exc:
                    return 400, _error_body("invalid_argument", str(exc))
            if path_matched:
                return 405, _error_body("method_not_allowed", f"{method} is not allowed on {path}")
            return 404, _error_body("not_found", f"no route for {path}")

    # Policy helpers ---------------------------------------------------------
    def _can_read(self, principal: Principal, object_type: str) -> bool:
        return self.engine.policies.decide(principal, "read", None, object_type).allowed

    def _require_any_read(self, principal: Principal) -> None:
        for name in self.registry.schema.object_types:
            if self._can_read(principal, name):
                return
        raise ApiError(403, "forbidden", f"{principal.id!r} has no read grant on any object type")

    def _object_type(self, name: str):
        ot = self.registry.schema.object_types.get(name)
        if ot is None:
            raise ApiError(404, "not_found", f"unknown object type {name!r}")
        return ot

    def _require_read(self, principal: Principal, object_type: str):
        ot = self._object_type(object_type)
        if not self._can_read(principal, object_type):
            raise ApiError(403, "forbidden", f"{principal.id!r} may not read {object_type}")
        return ot

    def _visible_view(self, principal: Principal) -> OntologyRegistry:
        """A read-only registry view holding only the rows and links the
        principal may see, so traversal and path search never route through a
        hidden object (nor disclose its id as a ``via`` hop)."""
        view = OntologyRegistry(schema=self.registry.schema)
        hidden: set[str] = set()
        for oid, obj in self.registry.objects.items():
            if self.engine.policies.read_object(principal, obj) is None:
                hidden.add(oid)
            else:
                view.objects[oid] = obj
        view.links = [
            dict(link)
            for link in self.registry.links
            if link["source"] not in hidden and link["target"] not in hidden
        ]
        return view

    # Shared payload builders ------------------------------------------------
    def _schema_payload(self, principal: Principal) -> dict[str, Any]:
        self._require_any_read(principal)
        schema = self.registry.schema
        raw = schema.to_dict()
        readable = {name for name in schema.object_types if self._can_read(principal, name)}
        return {
            "object_types": [t for t in raw["object_types"] if t["name"] in readable],
            "link_types": [
                link
                for link in raw["link_types"]
                if link["source_type"] in readable and link["target_type"] in readable
            ],
            "metrics": [
                describe_metric(self.registry, name)
                for name, metric in schema.metrics.items()
                if metric.object_type in readable
            ],
        }

    def _search(
        self, principal: Principal, object_type: str, where: dict[str, Any], limit: int
    ) -> dict[str, Any]:
        ot = self._require_read(principal, object_type)
        for key, value in where.items():
            prop = ot.property(key)
            if prop is None:
                raise ApiError(400, "validation_error", f"where uses unknown property {ot.name}.{key}")
            # Type-check only; None filters for "is null" are allowed here.
            PropertyDef(prop.name, prop.type).check_value(value)
        rows = []
        for obj in self.registry.objects.values():
            if obj.type != object_type:
                continue
            visible = self.engine.policies.read_object(principal, obj)
            if visible is None:
                continue
            # Filters run on the visible columns only: a where on a masked
            # column matches nothing rather than revealing hidden values.
            if where and not all(_strict_equal(visible.get(k), v) for k, v in where.items()):
                continue
            rows.append({"id": obj.id, "type": obj.type, "properties": visible})
            if len(rows) >= limit:
                break
        return {"object_type": object_type, "count": len(rows), "objects": rows}

    def _get_object(self, principal: Principal, object_type: str, key: Any) -> dict[str, Any]:
        self._require_read(principal, object_type)
        obj = self.registry.find_by_key(object_type, key)
        if obj is None:
            raise ApiError(404, "not_found", f"no {object_type} with key {key!r}")
        visible = self.engine.policies.read_object(principal, obj)
        if visible is None:
            raise ApiError(404, "not_found", f"no {object_type} with key {key!r}")
        return {"object": {"id": obj.id, "type": obj.type, "properties": visible}}

    def _metrics_payload(self, principal: Principal) -> dict[str, Any]:
        self._require_any_read(principal)
        schema = self.registry.schema
        metrics = [
            describe_metric(self.registry, name)
            for name, metric in schema.metrics.items()
            if self._can_read(principal, metric.object_type)
        ]
        return {"metrics": metrics, "count": len(metrics)}

    def _metric_payload(
        self, principal: Principal, name: str, where: dict[str, Any], group_by: Any
    ) -> dict[str, Any]:
        metric = self.registry.schema.metrics.get(name)
        if metric is None:
            raise ApiError(404, "not_found", f"unknown metric {name!r}")
        self._require_read(principal, metric.object_type)
        if group_by is not None and (isinstance(group_by, (list, tuple)) and not group_by):
            raise ApiError(400, "invalid_argument", "group_by must name at least one property")
        value = evaluate_metric(self.registry, name, where=where or None, group_by=group_by)
        out: dict[str, Any] = {"metric": describe_metric(self.registry, name)}
        if group_by is None:
            out["value"] = value
        else:
            out["rows"] = value
        return out

    def _lineage_payload(
        self, principal: Principal, nid: str, view: str, max_depth: int
    ) -> dict[str, Any]:
        self._require_any_read(principal)
        graph = self.lineage
        if graph is None:
            raise ApiError(404, "not_found", "no lineage graph is attached to this service")
        if view not in LINEAGE_VIEWS:
            raise ApiError(400, "invalid_argument", f"view must be one of {', '.join(LINEAGE_VIEWS)}")
        if not isinstance(nid, str) or nid not in graph.nodes:
            raise ApiError(404, "not_found", f"unknown lineage node {nid!r}")
        if view == "impact":
            result: Any = graph.impact_analysis(nid, max_depth)
        elif view == "upstream":
            result = graph.upstream(nid, max_depth)
        elif view == "downstream":
            result = graph.downstream(nid, max_depth)
        else:
            result = graph.edges_of(nid)
        return {"node": nid, "view": view, "result": result}

    def _require_object(self, principal: Principal, obj_id: str):
        obj = self.registry.objects.get(obj_id)
        if obj is None:
            raise ApiError(404, "not_found", f"unknown object {obj_id!r}")
        self._require_read(principal, obj.type)
        return obj

    def _neighbours_payload(
        self,
        principal: Principal,
        obj_id: str,
        link_types: list[str] | None,
        direction: str,
        object_type: str | None,
    ) -> dict[str, Any]:
        self._require_object(principal, obj_id)
        if object_type is not None:
            self._object_type(object_type)
        view = self._visible_view(principal)
        if obj_id not in view.objects:
            raise ApiError(404, "not_found", f"unknown object {obj_id!r}")
        rows = neighbours(view, obj_id, link_types=link_types, direction=direction, object_type=object_type)
        visible_rows = []
        for row in rows:
            target = view.objects[row["object"]["id"]]
            visible = self.engine.policies.read_object(principal, target)
            if visible is None:  # pragma: no cover - the view already excludes hidden rows
                continue
            visible_rows.append(
                {
                    "link_type": row["link_type"],
                    "direction": row["direction"],
                    "object": {"id": target.id, "type": target.type, "properties": visible},
                }
            )
        return {"object_id": obj_id, "count": len(visible_rows), "neighbours": visible_rows}

    def _expand_payload(
        self,
        principal: Principal,
        obj_id: str,
        max_depth: int,
        link_types: list[str] | None,
        direction: str,
    ) -> dict[str, Any]:
        self._require_object(principal, obj_id)
        view = self._visible_view(principal)
        if obj_id not in view.objects:
            raise ApiError(404, "not_found", f"unknown object {obj_id!r}")
        rows = expand(view, obj_id, max_depth=max_depth, link_types=link_types, direction=direction)
        visible_rows = []
        for row in rows:
            target = view.objects[row["object"]["id"]]
            visible = self.engine.policies.read_object(principal, target)
            if visible is None:  # pragma: no cover - the view already excludes hidden rows
                continue
            visible_rows.append(
                {
                    "depth": row["depth"],
                    "via": row["via"],
                    "link_type": row["link_type"],
                    "direction": row["direction"],
                    "object": {"id": target.id, "type": target.type, "properties": visible},
                }
            )
        return {"object_id": obj_id, "count": len(visible_rows), "objects": visible_rows}

    def _paths_payload(
        self,
        principal: Principal,
        source_id: str,
        target_id: str,
        max_depth: int,
        limit: int,
        link_types: list[str] | None,
        direction: str,
    ) -> dict[str, Any]:
        self._require_object(principal, source_id)
        self._require_object(principal, target_id)
        view = self._visible_view(principal)
        if source_id not in view.objects or target_id not in view.objects:
            raise ApiError(404, "not_found", "no such object")
        paths = find_paths(
            view,
            source_id,
            target_id,
            max_depth=max_depth,
            link_types=link_types,
            direction=direction,
            limit=limit,
        )
        return {
            "source_id": source_id,
            "target_id": target_id,
            "count": len(paths),
            "paths": paths,
        }

    def _audit_payload(self, principal: Principal, match: dict[str, Any], limit: int) -> dict[str, Any]:
        if "admin" not in principal.roles:
            raise ApiError(403, "forbidden", "the audit log is admin-only")
        audit = self.engine.audit
        entries = audit.entries(**match)
        return {
            "count": len(entries),
            "entries": entries[-limit:],
            "head": audit.head,
            "verified": audit.verify(),
        }

    # Route handlers ---------------------------------------------------------
    def _route_schema(self, principal, match, query, body):
        return 200, {"ok": True, "schema": self._schema_payload(principal)}

    def _route_search(self, principal, match, query, body):
        object_type = unquote(match["type"])
        where = _parse_where(_q(query, "where"))
        limit = _parse_int(_q(query, "limit"), "limit", minimum=1, maximum=MAX_LIMIT, default=DEFAULT_LIMIT)
        return 200, {"ok": True, **self._search(principal, object_type, where, limit)}

    def _route_object(self, principal, match, query, body):
        object_type = unquote(match["type"])
        ot = self._require_read(principal, object_type)
        ref = unquote(match["oid"])
        # Accept either the internal object id or the type's primary key.
        obj = self.registry.objects.get(ref)
        if obj is not None and obj.type != ot.name:
            obj = None
        if obj is None:
            obj = self.registry.find_by_key(ot.name, ref)
        if obj is None:
            raise ApiError(404, "not_found", "no such object")
        visible = self.engine.policies.read_object(principal, obj)
        if visible is None:
            raise ApiError(404, "not_found", "no such object")
        return 200, {"ok": True, "object": {"id": obj.id, "type": obj.type, "properties": visible}}

    def _route_metrics(self, principal, match, query, body):
        return 200, {"ok": True, **self._metrics_payload(principal)}

    def _route_metric(self, principal, match, query, body):
        name = unquote(match["name"])
        where = _parse_where(_q(query, "where"))
        group_by = _parse_list(_q(query, "group_by"), "group_by")
        return 200, {"ok": True, **self._metric_payload(principal, name, where, group_by)}

    def _route_lineage(self, principal, match, query, body):
        nid = unquote(match["nid"])
        view = _q(query, "view") or "impact"
        max_depth = _parse_int(
            _q(query, "max_depth"), "max_depth", minimum=1, maximum=MAX_LINEAGE_DEPTH, default=MAX_LINEAGE_DEPTH
        )
        return 200, {"ok": True, **self._lineage_payload(principal, nid, view, max_depth)}

    def _route_neighbours(self, principal, match, query, body):
        payload = self._neighbours_payload(
            principal,
            unquote(match["oid"]),
            _parse_list(_q(query, "link_types"), "link_types"),
            _parse_direction(_q(query, "direction")),
            _q(query, "object_type"),
        )
        return 200, {"ok": True, **payload}

    def _route_expand(self, principal, match, query, body):
        payload = self._expand_payload(
            principal,
            unquote(match["oid"]),
            _parse_int(_q(query, "max_depth"), "max_depth", minimum=1, maximum=MAX_GRAPH_DEPTH, default=2),
            _parse_list(_q(query, "link_types"), "link_types"),
            _parse_direction(_q(query, "direction")),
        )
        return 200, {"ok": True, **payload}

    def _route_paths(self, principal, match, query, body):
        payload = self._paths_payload(
            principal,
            unquote(match["source"]),
            unquote(match["target"]),
            _parse_int(_q(query, "max_depth"), "max_depth", minimum=1, maximum=MAX_GRAPH_DEPTH, default=4),
            _parse_int(_q(query, "limit"), "limit", minimum=1, maximum=MAX_PATHS, default=100),
            _parse_list(_q(query, "link_types"), "link_types"),
            _parse_direction(_q(query, "direction")),
        )
        return 200, {"ok": True, **payload}

    def _route_tools(self, principal, match, query, body):
        self._require_any_read(principal)
        return 200, {"ok": True, "tools": self.describe_tools()}

    def _route_tool_call(self, principal, match, query, body):
        return self.call_tool(principal, unquote(match["name"]), body)

    def _route_action(self, principal, match, query, body):
        name = unquote(match["name"])
        allowed = {"object_id", "object_key", "params", "dry_run"}
        unknown = sorted(set(body) - allowed)
        if unknown:
            raise ApiError(400, "invalid_argument", f"unknown fields {unknown}")
        params = body.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, Mapping):
            raise ApiError(400, "invalid_argument", "params must be an object")
        dry_run = body.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ApiError(400, "invalid_argument", "dry_run must be a boolean")
        return self._apply(
            principal,
            name,
            object_id=body.get("object_id"),
            object_key=body.get("object_key"),
            params=params,
            dry_run=dry_run,
        )

    def _route_audit(self, principal, match, query, body):
        limit = _parse_int(_q(query, "limit"), "limit", minimum=1, maximum=1000, default=DEFAULT_LIMIT)
        match_filter = {
            key: _q(query, key)
            for key in ("outcome", "action", "principal", "object_type")
            if _q(query, key) is not None
        }
        return 200, {"ok": True, **self._audit_payload(principal, match_filter, limit)}

    # Actions ----------------------------------------------------------------
    def _apply(
        self,
        principal: Principal,
        action_name: str,
        *,
        object_id: Any,
        object_key: Any,
        params: Mapping[str, Any],
        dry_run: bool,
        tool: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        result = self.engine.apply(
            principal,
            action_name,
            object_id=object_id,
            object_key=object_key,
            params=params,
            dry_run=dry_run,
        )
        if result.ok:
            status = 200
        elif result.outcome == "denied":
            status = 403
        else:
            status = 400
        body: dict[str, Any] = {"ok": result.ok, "result": result.to_dict()}
        if tool is not None:
            body["tool"] = tool
        return status, body

    # Tools ------------------------------------------------------------------
    def describe_tools(self) -> list[dict[str, Any]]:
        """MCP-style descriptors for every read/query tool and governed action."""
        tools = [copy.deepcopy(t) for t in _READ_TOOLS]
        tools.extend(self.engine.describe())
        tools.sort(key=lambda t: t["name"])
        return tools

    def call_tool(
        self, principal: Principal, name: str, arguments: Mapping[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        """Run one MCP-style tool call; returns ``(status, body)``."""
        if not isinstance(principal, Principal):
            raise TypeError("principal must be a Principal")
        if not isinstance(name, str) or not name:
            raise TypeError("tool name must be a non-empty string")
        args = {} if arguments is None else arguments
        if not isinstance(args, Mapping):
            return 400, _error_body("invalid_argument", "tool arguments must be an object")
        with self._lock:
            try:
                return self._call_tool(principal, name, dict(args))
            except ApiError as exc:
                return exc.status, _error_body(exc.code, exc.message)
            except (OntologySchemaError, LineageError) as exc:
                return 400, _error_body("validation_error", str(exc))
            except ValueError as exc:
                return 400, _error_body("invalid_argument", str(exc))

    @staticmethod
    def _check_args(args: Mapping[str, Any], allowed: tuple[str, ...]) -> None:
        unknown = sorted(set(args) - set(allowed))
        if unknown:
            raise ApiError(400, "invalid_argument", f"unknown arguments {unknown}")

    def _call_tool(self, principal: Principal, name: str, args: dict[str, Any]):
        if not name.startswith("ontology."):
            raise ApiError(404, "unknown_tool", f"unknown tool {name!r}")
        short = name[len("ontology."):]
        if short in self.engine.action_types:
            return self._tool_action(principal, name, short, args)
        handler = {
            "describe_schema": self._tool_describe_schema,
            "search_objects": self._tool_search,
            "get_object": self._tool_get_object,
            "list_metrics": self._tool_list_metrics,
            "evaluate_metric": self._tool_evaluate_metric,
            "neighbours": self._tool_neighbours,
            "expand": self._tool_expand,
            "find_paths": self._tool_find_paths,
            "impact_analysis": self._tool_impact,
            "audit_log": self._tool_audit,
        }.get(short)
        if handler is None:
            raise ApiError(404, "unknown_tool", f"unknown tool {name!r}")
        return handler(principal, name, args)

    def _tool_describe_schema(self, principal, name, args):
        self._check_args(args, ())
        return 200, {"ok": True, "tool": name, "schema": self._schema_payload(principal)}

    def _tool_search(self, principal, name, args):
        self._check_args(args, ("object_type", "where", "limit"))
        object_type = args.get("object_type")
        if not isinstance(object_type, str) or not object_type:
            raise ApiError(400, "invalid_argument", "object_type is required")
        where = _parse_where(args.get("where"))
        limit = _parse_int(args.get("limit"), "limit", minimum=1, maximum=MAX_LIMIT, default=DEFAULT_LIMIT)
        return 200, {"ok": True, "tool": name, **self._search(principal, object_type, where, limit)}

    def _tool_get_object(self, principal, name, args):
        self._check_args(args, ("object_type", "key"))
        object_type = args.get("object_type")
        if not isinstance(object_type, str) or not object_type:
            raise ApiError(400, "invalid_argument", "object_type is required")
        if "key" not in args:
            raise ApiError(400, "invalid_argument", "key is required")
        return 200, {"ok": True, "tool": name, **self._get_object(principal, object_type, args["key"])}

    def _tool_list_metrics(self, principal, name, args):
        self._check_args(args, ())
        return 200, {"ok": True, "tool": name, **self._metrics_payload(principal)}

    def _tool_evaluate_metric(self, principal, name, args):
        self._check_args(args, ("name", "where", "group_by"))
        metric_name = args.get("name")
        if not isinstance(metric_name, str) or not metric_name:
            raise ApiError(400, "invalid_argument", "name is required")
        where = _parse_where(args.get("where"))
        group_by = args.get("group_by")
        if group_by is not None:
            group_by = _parse_list(group_by, "group_by")
            if group_by is None:
                raise ApiError(400, "invalid_argument", "group_by must name at least one property")
        return 200, {
            "ok": True,
            "tool": name,
            **self._metric_payload(principal, metric_name, where, group_by),
        }

    def _tool_neighbours(self, principal, name, args):
        self._check_args(args, ("object_id", "link_types", "direction", "object_type"))
        obj_id = args.get("object_id")
        if not isinstance(obj_id, str) or not obj_id:
            raise ApiError(400, "invalid_argument", "object_id is required")
        object_type = args.get("object_type")
        if object_type is not None and not isinstance(object_type, str):
            raise ApiError(400, "invalid_argument", "object_type must be a string")
        payload = self._neighbours_payload(
            principal,
            obj_id,
            _parse_list(args.get("link_types"), "link_types"),
            _parse_direction(args.get("direction")),
            object_type,
        )
        return 200, {"ok": True, "tool": name, **payload}

    def _tool_expand(self, principal, name, args):
        self._check_args(args, ("object_id", "max_depth", "link_types", "direction"))
        obj_id = args.get("object_id")
        if not isinstance(obj_id, str) or not obj_id:
            raise ApiError(400, "invalid_argument", "object_id is required")
        payload = self._expand_payload(
            principal,
            obj_id,
            _parse_int(args.get("max_depth"), "max_depth", minimum=1, maximum=MAX_GRAPH_DEPTH, default=2),
            _parse_list(args.get("link_types"), "link_types"),
            _parse_direction(args.get("direction")),
        )
        return 200, {"ok": True, "tool": name, **payload}

    def _tool_find_paths(self, principal, name, args):
        self._check_args(args, ("source_id", "target_id", "max_depth", "limit", "link_types", "direction"))
        source_id = args.get("source_id")
        target_id = args.get("target_id")
        if not isinstance(source_id, str) or not source_id or not isinstance(target_id, str) or not target_id:
            raise ApiError(400, "invalid_argument", "source_id and target_id are required")
        payload = self._paths_payload(
            principal,
            source_id,
            target_id,
            _parse_int(args.get("max_depth"), "max_depth", minimum=1, maximum=MAX_GRAPH_DEPTH, default=4),
            _parse_int(args.get("limit"), "limit", minimum=1, maximum=MAX_PATHS, default=100),
            _parse_list(args.get("link_types"), "link_types"),
            _parse_direction(args.get("direction")),
        )
        return 200, {"ok": True, "tool": name, **payload}

    def _tool_impact(self, principal, name, args):
        self._check_args(args, ("node", "view", "max_depth"))
        nid = args.get("node")
        if not isinstance(nid, str) or not nid:
            raise ApiError(400, "invalid_argument", "node is required")
        view = args.get("view") or "impact"
        max_depth = _parse_int(
            args.get("max_depth"), "max_depth", minimum=1, maximum=MAX_LINEAGE_DEPTH, default=MAX_LINEAGE_DEPTH
        )
        return 200, {
            "ok": True,
            "tool": name,
            **self._lineage_payload(principal, nid, view, max_depth),
        }

    def _tool_audit(self, principal, name, args):
        self._check_args(args, ("outcome", "action", "principal", "limit"))
        limit = _parse_int(args.get("limit"), "limit", minimum=1, maximum=1000, default=DEFAULT_LIMIT)
        match_filter = {
            key: args[key] for key in ("outcome", "action", "principal") if args.get(key) is not None
        }
        return 200, {"ok": True, "tool": name, **self._audit_payload(principal, match_filter, limit)}

    def _tool_action(self, principal, tool_name, action_name, args):
        action = self.engine.action_types[action_name]
        reserved = {"object_id", "object_key", "dry_run"}
        allowed = reserved | {p.name for p in action.params}
        unknown = sorted(set(args) - allowed)
        if unknown:
            raise ApiError(400, "invalid_argument", f"tool {tool_name!r} has no arguments {unknown}")
        dry_run = args.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ApiError(400, "invalid_argument", "dry_run must be a boolean")
        params = {k: v for k, v in args.items() if k not in reserved}
        return self._apply(
            principal,
            action_name,
            object_id=args.get("object_id"),
            object_key=args.get("object_key"),
            params=params,
            dry_run=dry_run,
            tool=tool_name,
        )


# HTTP adapter ----------------------------------------------------------------
def make_handler(service: OntologyService, authenticate: Callable[[dict[str, str]], Any], *, max_body: int = MAX_BODY_BYTES):
    """Build a ``BaseHTTPRequestHandler`` subclass bound to ``service``.

    ``authenticate(headers)`` gets the request headers (lower-cased names) and
    returns a :class:`Principal` to admit the request, or anything else (None)
    to reject it with 401. An exception from it is treated as a rejection.
    """
    if not isinstance(service, OntologyService):
        raise TypeError("service must be an OntologyService")
    if not callable(authenticate):
        raise TypeError("authenticate must be callable")
    if isinstance(max_body, bool) or not isinstance(max_body, int) or max_body < 1:
        raise ValueError("max_body must be a positive integer")

    class OntologyRequestHandler(BaseHTTPRequestHandler):
        server_version = "ScalvsOntology/1.0"
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch("GET")

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch("POST")

        def _dispatch(self, method: str) -> None:
            try:
                principal = authenticate({k.lower(): v for k, v in self.headers.items()})
            except Exception:
                principal = None
            if not isinstance(principal, Principal):
                self._send(401, _error_body("unauthenticated", "authentication required"))
                return
            parts = urlsplit(self.path)
            body: dict[str, Any] | None = None
            if method == "POST":
                raw_length = self.headers.get("Content-Length")
                try:
                    length = int(raw_length) if raw_length is not None else 0
                except ValueError:
                    self._send(400, _error_body("invalid_argument", "Content-Length must be an integer"))
                    return
                if length < 0:
                    self._send(400, _error_body("invalid_argument", "Content-Length must not be negative"))
                    return
                if length > max_body:
                    self.close_connection = True
                    self._send(413, _error_body("payload_too_large", f"request body exceeds {max_body} bytes"))
                    return
                raw = self.rfile.read(length) if length else b""
                if raw.strip():
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        self._send(400, _error_body("invalid_json", "request body is not valid JSON"))
                        return
                    if not isinstance(body, dict):
                        self._send(400, _error_body("invalid_body", "request body must be a JSON object"))
                        return
                else:
                    body = {}
            query = parse_qs(parts.query, keep_blank_values=True)
            try:
                status, payload = service.handle(principal, method, parts.path, body=body, query=query)
            except Exception:
                # Never leak a traceback or close the socket on a bug: answer
                # with a generic 500 body.
                status, payload = 500, _error_body("internal_error", "the request could not be completed")
            self._send(status, payload)

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            try:
                data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
            except (TypeError, ValueError):
                status = 500
                data = json.dumps(_error_body("serialization_error", "response could not be encoded")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            # Never log request lines or bodies by default: they can carry
            # object keys and message text. Deployers may subclass to log.
            return

    return OntologyRequestHandler


class OntologyHTTPServer(ThreadingHTTPServer):
    """Loopback-first threaded HTTP server for the ontology API."""

    daemon_threads = True
    allow_reuse_address = True


def make_http_server(
    service: OntologyService,
    authenticate: Callable[[dict[str, str]], Any],
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    max_body: int = MAX_BODY_BYTES,
) -> OntologyHTTPServer:
    """Create (but do not start) an HTTP server for ``service``.

    ``port=0`` picks a free port; read the bound address from
    ``server.server_address``. The default host is loopback only.
    """
    handler = make_handler(service, authenticate, max_body=max_body)
    return OntologyHTTPServer((host, port), handler)


def serve(
    service: OntologyService,
    authenticate: Callable[[dict[str, str]], Any],
    host: str = "127.0.0.1",
    port: int = 8080,
    *,
    max_body: int = MAX_BODY_BYTES,
) -> None:
    """Run the HTTP adapter until interrupted."""
    server = make_http_server(service, authenticate, host, port, max_body=max_body)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# Convenience wiring ------------------------------------------------------------
def create_metatron_service(
    store_path: Any = None,
    audit_path: Any = None,
    lineage_path: Any = None,
    policies: Any = None,
) -> OntologyService:
    """A ready service for the Metatron bot domain, optionally file-backed."""
    from .ontology_domain import (
        build_metatron_lineage,
        create_metatron_action_engine,
        create_metatron_registry,
        metatron_policies,
    )

    registry = create_metatron_registry(OntologyPersistence(store_path) if store_path is not None else None)
    audit = AuditLog(audit_path) if audit_path is not None else None
    engine = create_metatron_action_engine(registry=registry, audit=audit, policies=policies)
    graph = LineageGraph(
        persistence=OntologyPersistence(lineage_path) if lineage_path is not None else None,
        schema=registry.schema,
    )
    build_metatron_lineage(graph, registry.schema)
    register_action_lineage(graph, engine.action_types.values())
    return OntologyService(registry, engine, graph)


__all__ = [
    "ApiError",
    "MAX_BODY_BYTES",
    "OntologyHTTPServer",
    "OntologyService",
    "ROUTES",
    "create_metatron_service",
    "make_handler",
    "make_http_server",
    "serve",
]
