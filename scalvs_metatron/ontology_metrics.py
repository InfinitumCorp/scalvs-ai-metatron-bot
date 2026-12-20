"""Governed metric evaluation and filtered object search over an OntologyRegistry.

Every metric is evaluated from its single canonical ``MetricDefinition`` in
the registry's schema, so an agent asking for ``resolution_rate`` always gets
the same computation. Results are plain JSON-safe values.

Filters are ``property -> exact value`` maps. Matching is type-strict for
booleans: ``True`` never matches the integer ``1`` and vice versa.

Ratio semantics: the denominator is the objects passing ``filter`` (plus any
caller ``where``); the numerator is the subset of those that also pass
``numerator_filter``. An empty denominator yields ``None``, not 0.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from .ontology import OntologyObject, OntologyRegistry
from .ontology_schema import MetricDefinition, ObjectType, OntologySchemaError

_MISSING = object()


def _same_value(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual is expected
    return actual == expected


def matches(properties: dict[str, Any], where: dict[str, Any]) -> bool:
    """True when every ``where`` entry equals the object's property."""
    for key, expected in where.items():
        if not _same_value(properties.get(key, None), expected):
            return False
    return True


def _require_schema(registry: OntologyRegistry):
    if registry.schema is None:
        raise OntologySchemaError("metrics and typed search need a registry with a schema")
    return registry.schema


def _check_where(object_type: ObjectType, where: Any, label: str = "where") -> dict[str, Any]:
    if where is None:
        return {}
    if not isinstance(where, dict):
        raise OntologySchemaError(f"{label} must be an object")
    for key in where:
        if object_type.property(key) is None:
            raise OntologySchemaError(f"{label} uses unknown property {object_type.name}.{key}")
    return where


def search_objects(
    registry: OntologyRegistry,
    object_type: str,
    where: dict[str, Any] | None = None,
    limit: int | None = None,
) -> list[OntologyObject]:
    """Objects of ``object_type`` whose properties match ``where``.

    Results keep registration order (preserved across persistence), so
    paging is stable.
    """
    schema = _require_schema(registry)
    ot = schema.require_object_type(object_type)
    where = _check_where(ot, where)
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise OntologySchemaError("limit must be a non-negative integer")
    found = [
        obj
        for obj in registry.objects.values()
        if obj.type == object_type and matches(obj.properties, where)
    ]
    return found if limit is None else found[:limit]


def _aggregate(metric: MetricDefinition, objects: list[OntologyObject]) -> Any:
    agg = metric.aggregation
    if agg == "count":
        return len(objects)
    if agg == "ratio":
        if not objects:
            return None
        hits = sum(1 for o in objects if matches(o.properties, metric.numerator_filter))
        return hits / len(objects)
    values = [
        o.properties[metric.property]
        for o in objects
        if isinstance(o.properties.get(metric.property), (int, float))
        and not isinstance(o.properties.get(metric.property), bool)
    ]
    if agg == "sum":
        return sum(values)
    if not values:
        return None
    if agg == "avg":
        return sum(values) / len(values)
    if agg == "min":
        return min(values)
    if agg == "max":
        return max(values)
    raise OntologySchemaError(f"unsupported aggregation {agg!r}")  # pragma: no cover


def _group_sort_key(value: Any) -> tuple[int, str]:
    return (1 if value is None else 0, json.dumps(value, sort_keys=True, default=str))


def evaluate_metric(
    registry: OntologyRegistry,
    name: str,
    where: dict[str, Any] | None = None,
    group_by: str | Iterable[str] | None = None,
) -> Any:
    """Evaluate the governed metric ``name``.

    Without ``group_by`` returns a single value. With ``group_by`` (one
    property name or a list of them) returns a list of
    ``{"group": {prop: value, ...}, "value": v}`` rows in a stable order.
    """
    schema = _require_schema(registry)
    metric = schema.require_metric(name)
    ot = schema.require_object_type(metric.object_type)
    where = _check_where(ot, where)
    base = [
        obj
        for obj in registry.objects.values()
        if obj.type == metric.object_type
        and matches(obj.properties, metric.filter)
        and matches(obj.properties, where)
    ]
    if group_by is None:
        return _aggregate(metric, base)

    keys = [group_by] if isinstance(group_by, str) else list(group_by)
    if not keys:
        raise OntologySchemaError("group_by must name at least one property")
    for key in keys:
        if not isinstance(key, str) or ot.property(key) is None:
            raise OntologySchemaError(f"group_by uses unknown property {ot.name}.{key}")
    groups: dict[str, tuple[dict[str, Any], list[OntologyObject]]] = {}
    for obj in base:
        group = {key: obj.properties.get(key) for key in keys}
        ident = json.dumps([group[k] for k in keys], sort_keys=True, default=str)
        groups.setdefault(ident, (group, []))[1].append(obj)
    rows = [{"group": group, "value": _aggregate(metric, members)} for group, members in groups.values()]
    rows.sort(key=lambda r: [_group_sort_key(r["group"][k]) for k in keys])
    return rows


def describe_metric(registry: OntologyRegistry, name: str) -> dict[str, Any]:
    """The canonical definition of a metric, for agents that need to explain a number."""
    metric = _require_schema(registry).require_metric(name)
    return {
        "name": metric.name,
        "object_type": metric.object_type,
        "aggregation": metric.aggregation,
        "property": metric.property,
        "filter": dict(metric.filter),
        "numerator_filter": dict(metric.numerator_filter),
        "description": metric.description,
        "unit": metric.unit,
    }
