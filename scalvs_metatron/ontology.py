"""Ontology object store: objects and links, validated against an OntologySchema.

Without a schema the registry accepts any object type (legacy, untyped mode).
With a schema every write is checked: object properties against their typed
Object Type, the primary key for uniqueness, deprecated types refused, and
links against their Link Type's source/target types and cardinality.
With a persistence backend every successful write is saved atomically.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from .ontology_schema import OntologySchema, OntologySchemaError
from .persistence import OntologyPersistence

STORE_FORMAT = 1


@dataclass
class OntologyObject:
    id: str
    type: str
    properties: dict[str, Any]
    schema_version: int = 1
    created_at: float = field(default_factory=time.time)


class OntologyRegistry:
    def __init__(
        self,
        persistence: OntologyPersistence | None = None,
        schema: OntologySchema | None = None,
    ):
        self.persistence = persistence
        self.schema = schema
        self.objects: dict[str, OntologyObject] = {}
        self.links: list[dict[str, str]] = []
        if persistence is not None:
            self._load(persistence.load())

    def _load(self, data: dict[str, Any]) -> None:
        if not data:
            return
        if data.get("format") != STORE_FORMAT:
            raise OntologySchemaError("unsupported ontology store format")
        if self.schema is None and "schema" in data:
            self.schema = OntologySchema.from_dict(data["schema"])
        try:
            for raw in data.get("objects", []):
                obj = OntologyObject(**raw)
                self.objects[obj.id] = obj
            for raw in data.get("links", []):
                self.links.append({"source": raw["source"], "target": raw["target"], "type": raw["type"]})
        except (TypeError, KeyError) as exc:
            raise OntologySchemaError(f"malformed ontology store: {exc}") from None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "format": STORE_FORMAT,
            "objects": [asdict(obj) for obj in self.objects.values()],
            "links": list(self.links),
        }
        if self.schema is not None:
            data["schema"] = self.schema.to_dict()
        return data

    def _sync(self) -> None:
        if self.persistence is not None:
            self.persistence.save(self.to_dict())

    def save(self) -> None:
        """Persist now, e.g. after schema changes."""
        self._sync()

    # Objects ------------------------------------------------------------
    def find_by_key(self, obj_type: str, key: Any) -> OntologyObject | None:
        if self.schema is None or obj_type not in self.schema.object_types:
            return None
        pk = self.schema.object_types[obj_type].primary_key
        for obj in self.objects.values():
            if obj.type == obj_type and obj.properties.get(pk) == key:
                return obj
        return None

    def register_object(self, obj_type: str, properties: dict[str, Any]) -> str:
        version = 1
        if self.schema is not None:
            ot = self.schema.require_object_type(obj_type)
            if ot.deprecated:
                raise OntologySchemaError(f"object type {obj_type!r} is deprecated")
            ot.check_record(properties)
            if self.find_by_key(obj_type, properties[ot.primary_key]) is not None:
                raise OntologySchemaError(
                    f"{obj_type} with {ot.primary_key}={properties[ot.primary_key]!r} already exists"
                )
            version = ot.version
        obj_id = str(uuid.uuid4())
        self.objects[obj_id] = OntologyObject(
            id=obj_id, type=obj_type, properties=dict(properties), schema_version=version
        )
        self._sync()
        return obj_id

    def update_object(self, obj_id: str, changes: dict[str, Any]) -> OntologyObject:
        obj = self.objects.get(obj_id)
        if obj is None:
            raise ValueError("Invalid object reference")
        merged = {**obj.properties, **changes}
        version = obj.schema_version
        if self.schema is not None:
            ot = self.schema.require_object_type(obj.type)
            ot.check_record(merged)
            if merged.get(ot.primary_key) != obj.properties.get(ot.primary_key):
                raise OntologySchemaError(f"{obj.type}.{ot.primary_key} is the primary key and cannot change")
            version = ot.version
        obj.properties = merged
        obj.schema_version = version
        self._sync()
        return obj

    # Links --------------------------------------------------------------
    def register_link(self, source_id: str, target_id: str, link_type: str) -> None:
        if source_id not in self.objects or target_id not in self.objects:
            raise ValueError("Invalid object reference")
        if self.schema is not None:
            self._check_link(source_id, target_id, link_type)
        self.links.append({"source": source_id, "target": target_id, "type": link_type})
        self._sync()

    def remove_link(self, source_id: str, target_id: str, link_type: str) -> bool:
        """Remove one link; returns False when it did not exist."""
        for index, link in enumerate(self.links):
            if link["source"] == source_id and link["target"] == target_id and link["type"] == link_type:
                del self.links[index]
                self._sync()
                return True
        return False

    def check_link(self, source_id: str, target_id: str, link_type: str) -> None:
        """Raise if ``register_link`` would refuse this link; changes nothing."""
        if source_id not in self.objects or target_id not in self.objects:
            raise ValueError("Invalid object reference")
        if self.schema is not None:
            self._check_link(source_id, target_id, link_type)

    def _check_link(self, source_id: str, target_id: str, link_type: str) -> None:
        lt = self.schema.require_link_type(link_type)
        src, dst = self.objects[source_id], self.objects[target_id]
        if src.type != lt.source_type or dst.type != lt.target_type:
            raise OntologySchemaError(
                f"link {link_type!r} joins {lt.source_type} -> {lt.target_type}, not {src.type} -> {dst.type}"
            )
        same_type = [l for l in self.links if l["type"] == link_type]
        if any(l["source"] == source_id and l["target"] == target_id for l in same_type):
            raise OntologySchemaError(f"link {link_type!r} {source_id} -> {target_id} already exists")
        if lt.target_is_single and any(l["source"] == source_id for l in same_type):
            raise OntologySchemaError(f"{lt.cardinality} link {link_type!r}: source already has a target")
        if lt.source_is_single and any(l["target"] == target_id for l in same_type):
            raise OntologySchemaError(f"{lt.cardinality} link {link_type!r}: target already has a source")
