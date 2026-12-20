"""Typed ontology schema: Object Types, Link Types and governed Metric Definitions.

This is the Unity-Catalog-style semantic layer. A schema says, once, which
object types exist (with a primary key and typed properties), how they may be
linked (direction and cardinality), and how every governed metric is computed.
Registration validates each definition; redefining a type bumps its schema
version and records the change in ``history``.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_FORMAT = 1

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")

# Property type name -> accepted Python types. bool is excluded from the
# numeric types on purpose: True must not pass as the integer 1.
PROPERTY_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "timestamp": (int, float),
    "json": (dict, list, str, int, float, bool),
}

CARDINALITIES = ("one_to_one", "one_to_many", "many_to_one", "many_to_many")

# Aggregations a metric may use, applied to a property of the object type.
AGGREGATIONS = ("count", "sum", "avg", "min", "max", "ratio")


class OntologySchemaError(ValueError):
    """A definition or a write does not satisfy the ontology schema."""


def _check_name(kind: str, name: Any) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise OntologySchemaError(
            f"{kind} name must start with a letter and use only letters, digits and _ (max 64): {name!r}"
        )
    return name


@dataclass(frozen=True)
class PropertyDef:
    name: str
    type: str
    required: bool = False
    description: str = ""

    def validate(self) -> None:
        _check_name("property", self.name)
        if self.type not in PROPERTY_TYPES:
            raise OntologySchemaError(
                f"property {self.name!r} has unknown type {self.type!r}; use one of {sorted(PROPERTY_TYPES)}"
            )

    def check_value(self, value: Any) -> None:
        if value is None:
            if self.required:
                raise OntologySchemaError(f"property {self.name!r} is required")
            return
        accepted = PROPERTY_TYPES[self.type]
        if isinstance(value, bool) and bool not in accepted:
            raise OntologySchemaError(f"property {self.name!r} must be {self.type}, not boolean")
        if not isinstance(value, accepted):
            raise OntologySchemaError(
                f"property {self.name!r} must be {self.type}, not {type(value).__name__}"
            )
        if isinstance(value, float) and value != value:
            raise OntologySchemaError(f"property {self.name!r} must not be NaN")


@dataclass(frozen=True)
class ObjectType:
    name: str
    primary_key: str
    properties: tuple[PropertyDef, ...]
    description: str = ""
    tags: tuple[str, ...] = ()
    deprecated: bool = False
    version: int = 1

    def validate(self) -> None:
        _check_name("object type", self.name)
        seen: set[str] = set()
        for prop in self.properties:
            prop.validate()
            if prop.name in seen:
                raise OntologySchemaError(f"object type {self.name!r} repeats property {prop.name!r}")
            seen.add(prop.name)
        pk = next((p for p in self.properties if p.name == self.primary_key), None)
        if pk is None:
            raise OntologySchemaError(
                f"object type {self.name!r}: primary key {self.primary_key!r} is not a property"
            )
        if pk.type not in ("string", "integer"):
            raise OntologySchemaError(f"object type {self.name!r}: primary key must be string or integer")
        if not pk.required:
            raise OntologySchemaError(f"object type {self.name!r}: primary key must be required")

    def property(self, name: str) -> PropertyDef | None:
        return next((p for p in self.properties if p.name == name), None)

    def check_record(self, record: Any) -> None:
        """Validate one object's properties against this type."""
        if not isinstance(record, dict):
            raise OntologySchemaError(f"{self.name} record must be an object")
        known = {p.name for p in self.properties}
        unknown = sorted(set(record) - known)
        if unknown:
            raise OntologySchemaError(f"{self.name} has no properties {unknown}")
        for prop in self.properties:
            prop.check_value(record.get(prop.name))

    def same_shape(self, other: "ObjectType") -> bool:
        mine = asdict(self)
        theirs = asdict(other)
        mine.pop("version")
        theirs.pop("version")
        return mine == theirs


@dataclass(frozen=True)
class LinkType:
    name: str
    source_type: str
    target_type: str
    cardinality: str = "many_to_many"
    description: str = ""

    def validate(self) -> None:
        _check_name("link type", self.name)
        if self.cardinality not in CARDINALITIES:
            raise OntologySchemaError(
                f"link type {self.name!r} has unknown cardinality {self.cardinality!r}; use one of {list(CARDINALITIES)}"
            )

    @property
    def source_is_single(self) -> bool:
        """Each target has at most one source (one_to_one, one_to_many)."""
        return self.cardinality in ("one_to_one", "one_to_many")

    @property
    def target_is_single(self) -> bool:
        """Each source has at most one target (one_to_one, many_to_one)."""
        return self.cardinality in ("one_to_one", "many_to_one")


@dataclass(frozen=True)
class MetricDefinition:
    """One governed KPI with one canonical computation.

    ``count``: number of objects of ``object_type`` passing ``filter``.
    ``sum``/``avg``/``min``/``max``: over numeric ``property``.
    ``ratio``: objects passing ``numerator_filter`` divided by objects passing
    ``filter`` (the denominator). Filters are property -> exact value maps.
    """

    name: str
    object_type: str
    aggregation: str
    property: str | None = None
    filter: dict[str, Any] = field(default_factory=dict)
    numerator_filter: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    unit: str = ""

    def validate(self, object_type: ObjectType) -> None:
        _check_name("metric", self.name)
        if self.aggregation not in AGGREGATIONS:
            raise OntologySchemaError(
                f"metric {self.name!r} has unknown aggregation {self.aggregation!r}; use one of {list(AGGREGATIONS)}"
            )
        for label, flt in (("filter", self.filter), ("numerator_filter", self.numerator_filter)):
            if not isinstance(flt, dict):
                raise OntologySchemaError(f"metric {self.name!r}: {label} must be an object")
            for key, value in flt.items():
                prop = object_type.property(key)
                if prop is None:
                    raise OntologySchemaError(
                        f"metric {self.name!r}: {label} uses unknown property {object_type.name}.{key}"
                    )
                if value is not None:
                    try:
                        prop.check_value(value)
                    except OntologySchemaError as exc:
                        raise OntologySchemaError(f"metric {self.name!r}: {label}: {exc}") from None
        if self.aggregation in ("sum", "avg", "min", "max"):
            prop = object_type.property(self.property or "")
            if prop is None:
                raise OntologySchemaError(
                    f"metric {self.name!r}: {self.aggregation} needs a property of {object_type.name}"
                )
            if prop.type not in ("integer", "number", "timestamp"):
                raise OntologySchemaError(f"metric {self.name!r}: property {prop.name!r} is not numeric")
        elif self.property is not None:
            raise OntologySchemaError(f"metric {self.name!r}: {self.aggregation} takes no property")
        if self.aggregation == "ratio" and not self.numerator_filter:
            raise OntologySchemaError(f"metric {self.name!r}: ratio needs a numerator_filter")
        if self.aggregation != "ratio" and self.numerator_filter:
            raise OntologySchemaError(f"metric {self.name!r}: only ratio takes a numerator_filter")


class OntologySchema:
    """Registry of object types, link types and metric definitions."""

    def __init__(self) -> None:
        self.object_types: dict[str, ObjectType] = {}
        self.link_types: dict[str, LinkType] = {}
        self.metrics: dict[str, MetricDefinition] = {}
        self.history: list[dict[str, Any]] = []

    def _record(self, event: str, kind: str, name: str, version: int | None = None) -> None:
        entry: dict[str, Any] = {"at": time.time(), "event": event, "kind": kind, "name": name}
        if version is not None:
            entry["version"] = version
        self.history.append(entry)

    # Object types -------------------------------------------------------
    def register_object_type(self, object_type: ObjectType) -> ObjectType:
        object_type.validate()
        current = self.object_types.get(object_type.name)
        if current is not None:
            if current.same_shape(object_type):
                return current
            object_type = ObjectType(**{**_object_type_fields(object_type), "version": current.version + 1})
            event = "updated"
        else:
            object_type = ObjectType(**{**_object_type_fields(object_type), "version": 1})
            event = "registered"
        self.object_types[object_type.name] = object_type
        self._record(event, "object_type", object_type.name, object_type.version)
        return object_type

    def deprecate_object_type(self, name: str) -> ObjectType:
        current = self.require_object_type(name)
        if current.deprecated:
            return current
        updated = ObjectType(**{**_object_type_fields(current), "deprecated": True, "version": current.version + 1})
        self.object_types[name] = updated
        self._record("deprecated", "object_type", name, updated.version)
        return updated

    def require_object_type(self, name: str) -> ObjectType:
        try:
            return self.object_types[name]
        except KeyError:
            raise OntologySchemaError(f"unknown object type {name!r}") from None

    # Link types ---------------------------------------------------------
    def register_link_type(self, link_type: LinkType) -> LinkType:
        link_type.validate()
        self.require_object_type(link_type.source_type)
        self.require_object_type(link_type.target_type)
        current = self.link_types.get(link_type.name)
        if current == link_type:
            return current
        if current is not None:
            raise OntologySchemaError(f"link type {link_type.name!r} is already defined differently")
        self.link_types[link_type.name] = link_type
        self._record("registered", "link_type", link_type.name)
        return link_type

    def require_link_type(self, name: str) -> LinkType:
        try:
            return self.link_types[name]
        except KeyError:
            raise OntologySchemaError(f"unknown link type {name!r}") from None

    # Metrics ------------------------------------------------------------
    def register_metric(self, metric: MetricDefinition) -> MetricDefinition:
        metric.validate(self.require_object_type(metric.object_type))
        current = self.metrics.get(metric.name)
        if current == metric:
            return current
        if current is not None:
            # One canonical computation per metric name.
            raise OntologySchemaError(f"metric {metric.name!r} is already defined differently")
        self.metrics[metric.name] = metric
        self._record("registered", "metric", metric.name)
        return metric

    def require_metric(self, name: str) -> MetricDefinition:
        try:
            return self.metrics[name]
        except KeyError:
            raise OntologySchemaError(f"unknown metric {name!r}") from None

    # Serialization ------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "format": SCHEMA_FORMAT,
            "object_types": [_object_type_to_dict(t) for t in self.object_types.values()],
            "link_types": [asdict(t) for t in self.link_types.values()],
            "metrics": [asdict(m) for m in self.metrics.values()],
            "history": list(self.history),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "OntologySchema":
        if not isinstance(data, dict) or data.get("format") != SCHEMA_FORMAT:
            raise OntologySchemaError("unsupported ontology schema format")
        schema = cls()
        try:
            for raw in data.get("object_types", []):
                props = tuple(PropertyDef(**p) for p in raw["properties"])
                ot = ObjectType(**{**raw, "properties": props, "tags": tuple(raw.get("tags", ()))})
                ot.validate()
                schema.object_types[ot.name] = ot
            for raw in data.get("link_types", []):
                lt = LinkType(**raw)
                lt.validate()
                schema.require_object_type(lt.source_type)
                schema.require_object_type(lt.target_type)
                schema.link_types[lt.name] = lt
            for raw in data.get("metrics", []):
                m = MetricDefinition(**raw)
                m.validate(schema.require_object_type(m.object_type))
                schema.metrics[m.name] = m
        except (TypeError, KeyError) as exc:
            raise OntologySchemaError(f"malformed ontology schema: {exc}") from None
        history = data.get("history", [])
        schema.history = list(history) if isinstance(history, list) else []
        return schema


def _object_type_fields(ot: ObjectType) -> dict[str, Any]:
    return {
        "name": ot.name,
        "primary_key": ot.primary_key,
        "properties": ot.properties,
        "description": ot.description,
        "tags": ot.tags,
        "deprecated": ot.deprecated,
        "version": ot.version,
    }


def _object_type_to_dict(ot: ObjectType) -> dict[str, Any]:
    out = asdict(ot)
    out["properties"] = [asdict(p) for p in ot.properties]
    out["tags"] = list(ot.tags)
    return out
