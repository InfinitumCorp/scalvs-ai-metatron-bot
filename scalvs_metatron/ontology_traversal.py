"""Link traversal over an OntologyRegistry: neighbours, bounded expansion and paths.

All queries read the registry's real link list; an adjacency index is built
once per call (O(links)) so results always reflect the current store.

Directions:
  ``out``  - follow links from source to target (e.g. session -> user)
  ``in``   - follow links backwards, target to source (e.g. user -> sessions)
  ``both`` - either way

Depth is bounded (``MAX_DEPTH``) and path enumeration is capped
(``MAX_PATHS``) so an agent query can never explode on a dense graph.
Ordering is deterministic: link registration order, breadth first.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Iterable

from .ontology import OntologyRegistry
from .ontology_schema import OntologySchemaError

DIRECTIONS = ("out", "in", "both")
MAX_DEPTH = 8
MAX_PATHS = 1000
MAX_EXPANSIONS = 200_000  # partial paths explored before find_paths gives up

Step = tuple[str, str, str]  # (link_type, direction taken, neighbour id)


def _check_direction(direction: Any) -> str:
    if direction not in DIRECTIONS:
        raise OntologySchemaError(f"direction must be one of {', '.join(DIRECTIONS)}")
    return direction


def _check_depth(depth: Any, label: str = "max_depth") -> int:
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1 or depth > MAX_DEPTH:
        raise OntologySchemaError(f"{label} must be an integer between 1 and {MAX_DEPTH}")
    return depth


def _check_link_types(registry: OntologyRegistry, link_types: Iterable[str] | None) -> frozenset[str] | None:
    if link_types is None:
        return None
    if isinstance(link_types, str):
        link_types = [link_types]
    names = list(link_types)
    for name in names:
        if not isinstance(name, str) or not name:
            raise OntologySchemaError("link_types must be non-empty strings")
        if registry.schema is not None:
            registry.schema.require_link_type(name)
    return frozenset(names)


def _check_object(registry: OntologyRegistry, obj_id: Any) -> str:
    if not isinstance(obj_id, str) or obj_id not in registry.objects:
        raise OntologySchemaError(f"unknown object {obj_id!r}")
    return obj_id


def _adjacency(
    registry: OntologyRegistry, direction: str, link_types: frozenset[str] | None
) -> dict[str, list[Step]]:
    adj: dict[str, list[Step]] = {}
    for link in registry.links:
        if link_types is not None and link["type"] not in link_types:
            continue
        if direction in ("out", "both"):
            adj.setdefault(link["source"], []).append((link["type"], "out", link["target"]))
        if direction in ("in", "both"):
            adj.setdefault(link["target"], []).append((link["type"], "in", link["source"]))
    return adj


def _object_summary(registry: OntologyRegistry, obj_id: str) -> dict[str, Any]:
    obj = registry.objects[obj_id]
    return {"id": obj.id, "type": obj.type, "properties": dict(obj.properties)}


def neighbours(
    registry: OntologyRegistry,
    obj_id: str,
    link_types: Iterable[str] | str | None = None,
    direction: str = "both",
    object_type: str | None = None,
) -> list[dict[str, Any]]:
    """Objects one link away from ``obj_id``.

    Each row: ``{"link_type", "direction", "object": {id, type, properties}}``.
    ``object_type`` keeps only neighbours of that type.
    """
    _check_object(registry, obj_id)
    direction = _check_direction(direction)
    allowed = _check_link_types(registry, link_types)
    if object_type is not None and registry.schema is not None:
        registry.schema.require_object_type(object_type)
    rows = []
    for link_type, taken, other in _adjacency(registry, direction, allowed).get(obj_id, []):
        if other not in registry.objects:
            continue
        if object_type is not None and registry.objects[other].type != object_type:
            continue
        rows.append({"link_type": link_type, "direction": taken, "object": _object_summary(registry, other)})
    return rows


def expand(
    registry: OntologyRegistry,
    obj_id: str,
    max_depth: int = 2,
    link_types: Iterable[str] | str | None = None,
    direction: str = "both",
) -> list[dict[str, Any]]:
    """Every object reachable from ``obj_id`` within ``max_depth`` hops.

    Breadth first; each object is reported once at its shortest depth with
    the id it was reached from (``via``). The start object is not included.
    """
    _check_object(registry, obj_id)
    direction = _check_direction(direction)
    max_depth = _check_depth(max_depth)
    adj = _adjacency(registry, direction, _check_link_types(registry, link_types))
    seen = {obj_id}
    queue = deque([(obj_id, 0)])
    found = []
    while queue:
        current, depth = queue.popleft()
        if depth == max_depth:
            continue
        for link_type, taken, other in adj.get(current, []):
            if other in seen or other not in registry.objects:
                continue
            seen.add(other)
            found.append({
                "depth": depth + 1,
                "via": current,
                "link_type": link_type,
                "direction": taken,
                "object": _object_summary(registry, other),
            })
            queue.append((other, depth + 1))
    return found


def find_paths(
    registry: OntologyRegistry,
    source_id: str,
    target_id: str,
    max_depth: int = 4,
    link_types: Iterable[str] | str | None = None,
    direction: str = "both",
    limit: int = 100,
) -> list[list[dict[str, str]]]:
    """Simple (cycle-free) paths from ``source_id`` to ``target_id``.

    A path is a list of hops ``{"from", "link_type", "direction", "to"}``;
    paths come back shortest first, at most ``limit`` (<= ``MAX_PATHS``).
    """
    _check_object(registry, source_id)
    _check_object(registry, target_id)
    direction = _check_direction(direction)
    max_depth = _check_depth(max_depth)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_PATHS:
        raise OntologySchemaError(f"limit must be an integer between 1 and {MAX_PATHS}")
    if source_id == target_id:
        return [[]]
    adj = _adjacency(registry, direction, _check_link_types(registry, link_types))
    paths: list[list[dict[str, str]]] = []
    # BFS over partial paths gives shortest-first ordering deterministically.
    queue: deque[tuple[str, list[dict[str, str]], frozenset[str]]] = deque(
        [(source_id, [], frozenset([source_id]))]
    )
    expansions = 0
    while queue and len(paths) < limit:
        current, hops, visited = queue.popleft()
        expansions += 1
        if expansions > MAX_EXPANSIONS:
            raise OntologySchemaError(
                "path search exceeded its budget; lower max_depth or restrict link_types"
            )
        if len(hops) == max_depth:
            continue
        for link_type, taken, other in adj.get(current, []):
            if other in visited or other not in registry.objects:
                continue
            hop = {"from": current, "link_type": link_type, "direction": taken, "to": other}
            if other == target_id:
                paths.append(hops + [hop])
                if len(paths) >= limit:
                    break
                continue
            queue.append((other, hops + [hop], visited | {other}))
    return paths


def shortest_path(
    registry: OntologyRegistry,
    source_id: str,
    target_id: str,
    max_depth: int = MAX_DEPTH,
    link_types: Iterable[str] | str | None = None,
    direction: str = "both",
) -> list[dict[str, str]] | None:
    """The first shortest path, or ``None`` when unreachable within ``max_depth``."""
    paths = find_paths(registry, source_id, target_id, max_depth, link_types, direction, limit=1)
    return paths[0] if paths else None
