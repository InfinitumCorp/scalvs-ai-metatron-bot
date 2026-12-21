"""Governed Action Types: the only sanctioned way for agents to change the ontology.

An :class:`ActionType` is declared once and bound to an Object Type. It names
typed parameters, pre-conditions on the target object, the properties it sets
(literal values or ``$param:<name>`` / ``$now`` / ``$principal`` references)
and optionally a link it (re)points to another object looked up by key.

:class:`ActionEngine.apply` runs every request through the same pipeline:

1. resolve the action and the target object (by object id or primary key);
2. validate the parameters against their declared types/choices;
3. evaluate the :class:`PolicySet` (RBAC by role, ABAC by row filters and
   principal-attribute matches, column-level allow/deny; deny wins and the
   default is deny);
4. check pre-conditions and plan the change (property before/after, link
   removals/additions), validating the merged record against the schema;
5. ``dry_run=True`` returns the plan without committing; otherwise it commits;
6. every outcome (committed, dry_run, denied, rejected) is appended to a
   hash-chained, append-only :class:`AuditLog`.

The same :class:`PolicySet` also masks columns and rows on reads
(:meth:`PolicySet.read_object`), so agents see what they are allowed to see.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .ontology import OntologyObject, OntologyRegistry
from .ontology_schema import PROPERTY_TYPES, OntologySchemaError, PropertyDef, _check_name

AUDIT_FORMAT = 1
GENESIS_HASH = "0" * 64
OUTCOMES = ("committed", "dry_run", "denied", "rejected")
PRECONDITION_OPS = ("eq", "ne", "in", "not_in")
MAX_STRING_PARAM = 4096

_JSON_SCHEMA_TYPES = {
    "string": {"type": "string"},
    "integer": {"type": "integer"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "timestamp": {"type": "number", "description": "Unix seconds"},
    "json": {},
}


class ActionError(ValueError):
    """An action definition is invalid."""


class AuditLogError(ValueError):
    """The audit log is malformed or its hash chain is broken."""


def _strict_equal(a: Any, b: Any) -> bool:
    """Equality that does not treat True as 1 or False as 0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


# Definitions -----------------------------------------------------------------
@dataclass(frozen=True)
class ActionParam:
    name: str
    type: str
    required: bool = False
    choices: tuple[Any, ...] = ()
    description: str = ""
    max_length: int = MAX_STRING_PARAM

    def validate(self) -> None:
        PropertyDef(self.name, self.type).validate()
        for choice in self.choices:
            PropertyDef(self.name, self.type).check_value(choice)

    def check(self, value: Any) -> None:
        PropertyDef(self.name, self.type, required=self.required).check_value(value)
        if value is None:
            return
        if isinstance(value, str) and len(value) > self.max_length:
            raise OntologySchemaError(f"parameter {self.name!r} is longer than {self.max_length} characters")
        if self.choices and not any(_strict_equal(value, c) for c in self.choices):
            raise OntologySchemaError(f"parameter {self.name!r} must be one of {list(self.choices)}")


@dataclass(frozen=True)
class LinkEdit:
    """Point the target object's ``link_type`` link at the object whose primary
    key is the value of parameter ``key_param`` (replacing a previous target
    when the link type allows only one)."""

    link_type: str
    key_param: str


@dataclass(frozen=True)
class ActionType:
    name: str
    object_type: str
    params: tuple[ActionParam, ...] = ()
    preconditions: Mapping[str, Any] = field(default_factory=dict)
    sets: Mapping[str, Any] = field(default_factory=dict)
    link: LinkEdit | None = None
    description: str = ""

    def param(self, name: str) -> ActionParam | None:
        return next((p for p in self.params if p.name == name), None)

    def written_columns(self) -> list[str]:
        return sorted(self.sets)

    def validate(self, registry: OntologyRegistry) -> None:
        _check_name("action", self.name)
        schema = registry.schema
        if schema is None:
            raise ActionError("governed actions need a registry with an ontology schema")
        ot = schema.require_object_type(self.object_type)
        names = set()
        for param in self.params:
            param.validate()
            if param.name in names:
                raise ActionError(f"action {self.name!r} repeats parameter {param.name!r}")
            names.add(param.name)
        for prop, condition in self.preconditions.items():
            if ot.property(prop) is None:
                raise ActionError(f"action {self.name!r}: precondition on unknown property {prop!r}")
            _normalise_condition(condition)
        if not self.sets and self.link is None:
            raise ActionError(f"action {self.name!r} changes nothing")
        for prop, value in self.sets.items():
            if ot.property(prop) is None:
                raise ActionError(f"action {self.name!r} sets unknown property {prop!r}")
            if prop == ot.primary_key:
                raise ActionError(f"action {self.name!r} must not set the primary key {prop!r}")
            if isinstance(value, str) and value.startswith("$param:"):
                ref = value[len("$param:"):]
                param = self.param(ref)
                if param is None:
                    raise ActionError(f"action {self.name!r} references unknown parameter {ref!r}")
                if param.type != ot.property(prop).type:
                    raise ActionError(
                        f"action {self.name!r}: parameter {ref!r} is {param.type} but {prop!r} is "
                        f"{ot.property(prop).type}"
                    )
            elif isinstance(value, str) and value.startswith("$") and value not in ("$now", "$principal"):
                raise ActionError(f"action {self.name!r}: unknown reference {value!r}")
        if self.link is not None:
            lt = schema.require_link_type(self.link.link_type)
            if lt.source_type != self.object_type:
                raise ActionError(f"action {self.name!r}: link {lt.name!r} does not start at {self.object_type}")
            if self.param(self.link.key_param) is None:
                raise ActionError(f"action {self.name!r}: link key parameter {self.link.key_param!r} is not declared")

    def tool_descriptor(self) -> dict[str, Any]:
        """An MCP-style tool descriptor (name, description, JSON input schema)."""
        properties: dict[str, Any] = {
            "object_id": {"type": "string", "description": "Ontology object id of the target."},
            "object_key": {"description": f"Primary key of the target {self.object_type}."},
            "dry_run": {"type": "boolean", "description": "Plan only; commit nothing.", "default": False},
        }
        required = []
        for param in self.params:
            spec = dict(_JSON_SCHEMA_TYPES[param.type])
            if param.description:
                spec["description"] = param.description
            if param.choices:
                spec["enum"] = list(param.choices)
            properties[param.name] = spec
            if param.required:
                required.append(param.name)
        return {
            "name": f"ontology.{self.name}",
            "description": self.description or f"Governed action on {self.object_type}.",
            "object_type": self.object_type,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        }


def _normalise_condition(condition: Any) -> tuple[str, Any]:
    if isinstance(condition, Mapping):
        if len(condition) != 1:
            raise ActionError("a precondition mapping must hold exactly one operator")
        op, value = next(iter(condition.items()))
        if op not in PRECONDITION_OPS:
            raise ActionError(f"precondition operator must be one of {PRECONDITION_OPS}: {op!r}")
        if op in ("in", "not_in") and not isinstance(value, (list, tuple)):
            raise ActionError(f"precondition {op!r} needs a list")
        return op, value
    return "eq", condition


def _condition_holds(actual: Any, condition: Any) -> bool:
    op, expected = _normalise_condition(condition)
    if op == "eq":
        return _strict_equal(actual, expected)
    if op == "ne":
        return not _strict_equal(actual, expected)
    hit = any(_strict_equal(actual, e) for e in expected)
    return hit if op == "in" else not hit


# Policies --------------------------------------------------------------------
@dataclass(frozen=True)
class Principal:
    id: str
    roles: tuple[str, ...] = ()
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ActionError("principal id must be a non-empty string")


@dataclass(frozen=True)
class PolicyRule:
    """One RBAC/ABAC rule.

    ``roles`` / ``actions`` / ``object_types`` select who and what ("*" = any;
    the pseudo-action ``read`` governs reads). ``row_filter`` limits the rule
    to objects whose properties equal the given values; ``match_attributes``
    maps an object property to a principal attribute that must equal it.
    ``columns`` is the set of columns an allow rule grants, or a deny rule
    forbids; ``None`` means every column (a column-less deny denies the row).
    """

    name: str
    effect: str = "allow"
    roles: tuple[str, ...] = ("*",)
    actions: tuple[str, ...] = ("*",)
    object_types: tuple[str, ...] = ("*",)
    row_filter: Mapping[str, Any] = field(default_factory=dict)
    match_attributes: Mapping[str, str] = field(default_factory=dict)
    columns: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.effect not in ("allow", "deny"):
            raise ActionError(f"policy {self.name!r}: effect must be allow or deny")
        for label, values in (("roles", self.roles), ("actions", self.actions), ("object_types", self.object_types)):
            if isinstance(values, str) or not values:
                raise ActionError(f"policy {self.name!r}: {label} must be a non-empty tuple")

    def applies(self, principal: Principal, action: str, obj: OntologyObject | None, object_type: str) -> bool:
        if "*" not in self.roles and not set(self.roles) & set(principal.roles):
            return False
        if "*" not in self.actions and action not in self.actions:
            return False
        if "*" not in self.object_types and object_type not in self.object_types:
            return False
        props = obj.properties if obj is not None else {}
        for prop, expected in self.row_filter.items():
            if not _strict_equal(props.get(prop), expected):
                return False
        for prop, attribute in self.match_attributes.items():
            wanted = principal.attributes.get(attribute)
            if wanted is None or not _strict_equal(props.get(prop), wanted):
                return False
        return True


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    rules: tuple[str, ...] = ()


class PolicySet:
    """Deny-by-default rule set; any matching deny wins over allows."""

    def __init__(self, rules: Iterable[PolicyRule] = ()):
        self.rules: list[PolicyRule] = []
        for rule in rules:
            self.add(rule)

    def add(self, rule: PolicyRule) -> None:
        if any(r.name == rule.name for r in self.rules):
            raise ActionError(f"policy {rule.name!r} already exists")
        self.rules.append(rule)

    def decide(
        self,
        principal: Principal,
        action: str,
        obj: OntologyObject | None,
        object_type: str,
        columns: Iterable[str] = (),
    ) -> PolicyDecision:
        columns = sorted(set(columns))
        matching = [r for r in self.rules if r.applies(principal, action, obj, object_type)]
        for rule in matching:
            if rule.effect != "deny":
                continue
            if rule.columns is None:
                return PolicyDecision(False, f"denied by policy {rule.name!r}", (rule.name,))
            blocked = sorted(set(rule.columns) & set(columns))
            if blocked:
                return PolicyDecision(False, f"policy {rule.name!r} denies columns {blocked}", (rule.name,))
        allows = [r for r in matching if r.effect == "allow"]
        if not allows:
            return PolicyDecision(False, f"no policy grants {action!r} on {object_type} to {principal.id!r}")
        if any(r.columns is None for r in allows):
            granted = None
        else:
            granted = set().union(*(set(r.columns) for r in allows))
        if granted is not None:
            missing = sorted(set(columns) - granted)
            if missing:
                return PolicyDecision(False, f"no policy grants columns {missing}", tuple(r.name for r in allows))
        return PolicyDecision(True, "allowed", tuple(r.name for r in allows))

    def read_object(self, principal: Principal, obj: OntologyObject) -> dict[str, Any] | None:
        """The object's properties visible to ``principal``, or None for a hidden row."""
        matching = [r for r in self.rules if r.applies(principal, "read", obj, obj.type)]
        if any(r.effect == "deny" and r.columns is None for r in matching):
            return None
        allows = [r for r in matching if r.effect == "allow"]
        if not allows:
            return None
        visible = set(obj.properties)
        if all(r.columns is not None for r in allows):
            visible &= set().union(*(set(r.columns) for r in allows))
        for rule in matching:
            if rule.effect == "deny" and rule.columns is not None:
                visible -= set(rule.columns)
        return {k: copy.deepcopy(v) for k, v in obj.properties.items() if k in visible}


# Audit log -------------------------------------------------------------------
def _entry_hash(entry: Mapping[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _last_line_hash(handle: Any, size: int) -> str | None:
    """Hash recorded on the last non-blank line of an open audit file, else None."""
    window = 8192
    while True:
        start = max(0, size - window)
        handle.seek(start)
        lines = handle.read(size - start).split(b"\n")
        if start:
            lines = lines[1:]  # first piece may be a partial line
        lines = [l for l in lines if l.strip()]
        if lines and (start == 0 or len(lines) > 1 or window >= size):
            try:
                value = json.loads(lines[-1]).get("hash")
            except (ValueError, RecursionError, AttributeError):
                return None
            return value if isinstance(value, str) else None
        if start == 0:
            return None
        window *= 2


class AuditLog:
    """Append-only, SHA-256 hash-chained audit log, optionally persisted as JSONL.

    Each entry stores ``prev_hash`` (the previous entry's hash, or 64 zeros)
    and its own ``hash`` over every other field. There is no update or delete
    API; callers get deep copies, and a tampered or truncated-in-the-middle
    file fails :meth:`verify` and refuses to load.
    """

    def __init__(self, path: str | os.PathLike[str] | None = None, *, clock: Callable[[], float] = time.time):
        self._entries: list[dict[str, Any]] = []
        self._clock = clock
        self.path = Path(path) if path is not None else None
        if self.path is not None and self.path.exists():
            self._load()

    def _load(self) -> None:
        assert self.path is not None
        try:
            text = self.path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise AuditLogError(f"{self.path}: not valid UTF-8") from None
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                raise AuditLogError(f"{self.path}:{number}: not valid JSON") from None
            if not isinstance(entry, dict):
                raise AuditLogError(f"{self.path}:{number}: entry must be an object")
            self._entries.append(entry)
        problem = self._first_problem()
        if problem is not None:
            self._entries = []
            raise AuditLogError(f"{self.path}: {problem}")

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def head(self) -> str:
        return self._entries[-1]["hash"] if self._entries else GENESIS_HASH

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(record, Mapping):
            raise AuditLogError("audit record must be a mapping")
        if record.get("outcome") not in OUTCOMES:
            raise AuditLogError(f"outcome must be one of {OUTCOMES}")
        try:
            # Round-trip through JSON so the in-memory entry is exactly what a
            # reload from disk yields (int keys -> str, tuples -> lists).
            entry = json.loads(json.dumps(dict(record), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise AuditLogError(f"audit record is not JSON-serialisable: {exc}") from None
        for reserved in ("format", "seq", "at", "prev_hash", "hash"):
            entry.pop(reserved, None)
        at = self._clock()
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise AuditLogError(f"audit clock must return a finite number, got {at!r}")
        entry.update(format=AUDIT_FORMAT, seq=len(self._entries) + 1, at=at, prev_hash=self.head)
        entry["hash"] = _entry_hash(entry)
        line = json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a+b") as handle:
                size = handle.seek(0, os.SEEK_END)
                # Another writer (or an edit) may have moved the file on since
                # it was loaded; appending would fork the hash chain.
                if _last_line_hash(handle, size) != (self.head if self._entries else None):
                    raise AuditLogError(f"{self.path}: file changed since it was loaded; reopen the log")
                # A last line without its newline would fuse with this record.
                prefix = b""
                if size:
                    handle.seek(size - 1)
                    if handle.read(1) != b"\n":
                        prefix = b"\n"
                handle.seek(0, os.SEEK_END)
                handle.write(prefix + line.encode("utf-8") + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
        self._entries.append(entry)
        return copy.deepcopy(entry)

    def entries(self, **match: Any) -> list[dict[str, Any]]:
        """Deep copies of the entries, optionally filtered by top-level fields."""
        return [
            copy.deepcopy(e)
            for e in self._entries
            if all(_strict_equal(e.get(k), v) for k, v in match.items())
        ]

    def _first_problem(self) -> str | None:
        prev = GENESIS_HASH
        for index, entry in enumerate(self._entries, 1):
            if entry.get("seq") != index:
                return f"entry {index}: sequence number is {entry.get('seq')!r}"
            if entry.get("prev_hash") != prev:
                return f"entry {index}: prev_hash does not match the previous entry"
            try:
                digest = _entry_hash(entry)
            except (TypeError, ValueError):
                return f"entry {index}: not canonical JSON"
            if entry.get("hash") != digest:
                return f"entry {index}: hash mismatch (entry was modified)"
            prev = digest
        return None

    def verify(self) -> bool:
        """True when the in-memory chain and, if persisted, the file are intact."""
        if self._first_problem() is not None:
            return False
        if self.path is not None:
            try:
                AuditLog(self.path)
                on_disk = [l for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]
            except (AuditLogError, OSError, UnicodeDecodeError):
                return False
            if len(on_disk) != len(self._entries):
                return False
            if on_disk and json.loads(on_disk[-1]).get("hash") != self.head:
                return False
        return True


# Engine ----------------------------------------------------------------------
@dataclass
class ActionResult:
    outcome: str
    action: str
    object_id: str | None
    reason: str = ""
    changes: dict[str, dict[str, Any]] = field(default_factory=dict)
    link_changes: list[dict[str, Any]] = field(default_factory=list)
    audit_hash: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome in ("committed", "dry_run")

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "ok": self.ok,
            "action": self.action,
            "object_id": self.object_id,
            "reason": self.reason,
            "changes": copy.deepcopy(self.changes),
            "link_changes": copy.deepcopy(self.link_changes),
            "audit_hash": self.audit_hash,
        }


class _Rejected(Exception):
    pass


def _jsonable(value: Any) -> Any:
    """Strict-JSON copy of ``value``; anything unrepresentable becomes its repr."""
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and value == value and value not in (float("inf"), float("-inf")):
        return value
    return repr(value)


class ActionEngine:
    def __init__(
        self,
        registry: OntologyRegistry,
        policies: PolicySet,
        audit: AuditLog | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ):
        if registry.schema is None:
            raise ActionError("governed actions need a registry with an ontology schema")
        self.registry = registry
        self.policies = policies
        self.audit = audit if audit is not None else AuditLog(clock=clock)
        self._clock = clock
        self.action_types: dict[str, ActionType] = {}

    def register(self, action: ActionType) -> ActionType:
        action.validate(self.registry)
        existing = self.action_types.get(action.name)
        if existing is not None and existing != action:
            raise ActionError(f"action {action.name!r} is already registered with a different definition")
        self.action_types[action.name] = action
        return action

    def describe(self) -> list[dict[str, Any]]:
        return [self.action_types[name].tool_descriptor() for name in sorted(self.action_types)]

    # Pipeline ---------------------------------------------------------------
    def apply(
        self,
        principal: Principal,
        action_name: str,
        *,
        object_id: str | None = None,
        object_key: Any = None,
        params: Mapping[str, Any] | None = None,
        dry_run: bool = False,
    ) -> ActionResult:
        if not isinstance(principal, Principal):
            raise TypeError("principal must be a Principal")
        params = dict(params or {})
        record: dict[str, Any] = {
            "principal": principal.id,
            "roles": sorted(principal.roles),
            "action": action_name,
            "object_type": None,
            "object_id": object_id,
            "object_key": object_key,
            "params": params,
            "dry_run": bool(dry_run),
        }
        result = ActionResult("rejected", action_name, object_id)
        try:
            action = self.action_types.get(action_name)
            if action is None:
                raise _Rejected(f"unknown action {action_name!r}")
            record["object_type"] = action.object_type
            obj = self._resolve(action, object_id, object_key)
            result.object_id = record["object_id"] = obj.id
            record["object_key"] = obj.properties.get(self.registry.schema.object_types[obj.type].primary_key)
            self._check_params(action, params)
            decision = self.policies.decide(principal, action.name, obj, obj.type, action.written_columns())
            record["policies"] = list(decision.rules)
            if not decision.allowed:
                result.outcome, result.reason = "denied", decision.reason
            else:
                self._check_preconditions(action, obj)
                changes, merged = self._plan_properties(action, obj, params, principal)
                link_plan = self._plan_link(action, obj, params)
                result.changes = changes
                result.link_changes = [
                    {"op": op, "type": t, "source": s, "target": d} for op, s, d, t in link_plan
                ]
                if dry_run:
                    result.outcome, result.reason = "dry_run", "planned; nothing committed"
                else:
                    self._commit(obj, merged, changes, link_plan)
                    result.outcome, result.reason = "committed", "applied"
        except _Rejected as exc:
            result.outcome, result.reason = "rejected", str(exc)
        except (OntologySchemaError, ValueError) as exc:
            result.outcome, result.reason = "rejected", str(exc)
        record.update(
            outcome=result.outcome,
            reason=result.reason,
            changes=result.changes,
            link_changes=result.link_changes,
        )
        result.audit_hash = self.audit.append(_jsonable(record))["hash"]
        return result

    def _resolve(self, action: ActionType, object_id: str | None, object_key: Any) -> OntologyObject:
        if (object_id is None) == (object_key is None):
            raise _Rejected("give exactly one of object_id or object_key")
        if object_id is not None:
            obj = self.registry.objects.get(object_id) if isinstance(object_id, str) else None
        else:
            obj = self.registry.find_by_key(action.object_type, object_key)
        if obj is None:
            raise _Rejected(f"no {action.object_type} matches the given target")
        if obj.type != action.object_type:
            raise _Rejected(f"action {action.name!r} applies to {action.object_type}, not {obj.type}")
        return obj

    @staticmethod
    def _check_params(action: ActionType, params: Mapping[str, Any]) -> None:
        unknown = sorted((k for k in params if k not in {p.name for p in action.params}), key=repr)
        if unknown:
            raise _Rejected(f"action {action.name!r} has no parameters {unknown}")
        for param in action.params:
            param.check(params.get(param.name))

    @staticmethod
    def _check_preconditions(action: ActionType, obj: OntologyObject) -> None:
        for prop, condition in action.preconditions.items():
            if not _condition_holds(obj.properties.get(prop), condition):
                raise _Rejected(
                    f"precondition failed: {obj.type}.{prop} is {obj.properties.get(prop)!r}, needs {condition!r}"
                )

    def _plan_properties(
        self, action: ActionType, obj: OntologyObject, params: Mapping[str, Any], principal: Principal
    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        updates: dict[str, Any] = {}
        for prop, value in action.sets.items():
            if isinstance(value, str) and value.startswith("$param:"):
                value = params.get(value[len("$param:"):])
            elif value == "$now":
                value = self._clock()
            elif value == "$principal":
                value = principal.id
            if value is None:
                continue  # an omitted optional parameter leaves the property as it is
            updates[prop] = copy.deepcopy(value)
        merged = {**obj.properties, **updates}
        self.registry.schema.require_object_type(obj.type).check_record(merged)
        changes = {
            prop: {"before": copy.deepcopy(obj.properties.get(prop)), "after": value}
            for prop, value in updates.items()
            if not _strict_equal(obj.properties.get(prop), value)
        }
        return changes, merged

    def _plan_link(
        self, action: ActionType, obj: OntologyObject, params: Mapping[str, Any]
    ) -> list[tuple[str, str, str, str]]:
        if action.link is None:
            return []
        lt = self.registry.schema.require_link_type(action.link.link_type)
        key = params.get(action.link.key_param)
        if key is None:
            return []
        target = self.registry.find_by_key(lt.target_type, key)
        if target is None:
            raise _Rejected(f"no {lt.target_type} with key {key!r} to link to")
        existing = [l for l in self.registry.links if l["type"] == lt.name and l["source"] == obj.id]
        if any(l["target"] == target.id for l in existing):
            return []
        removals = existing if lt.target_is_single else []
        held = list(self.registry.links)
        try:
            self.registry.links = [l for l in held if l not in removals]
            self.registry.check_link(obj.id, target.id, lt.name)
        finally:
            self.registry.links = held
        plan = [("remove", l["source"], l["target"], lt.name) for l in removals]
        plan.append(("add", obj.id, target.id, lt.name))
        return plan

    def _commit(
        self,
        obj: OntologyObject,
        merged: dict[str, Any],
        changes: Mapping[str, Any],
        link_plan: list[tuple[str, str, str, str]],
    ) -> None:
        if changes:
            self.registry.update_object(obj.id, {k: merged[k] for k in changes})
        for op, source, target, link_type in link_plan:
            if op == "remove":
                self.registry.remove_link(source, target, link_type)
            else:
                self.registry.register_link(source, target, link_type)

    # Reads ------------------------------------------------------------------
    def read(self, principal: Principal, object_type: str, limit: int = 100) -> list[dict[str, Any]]:
        """Objects of ``object_type`` visible to ``principal``, column-masked."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10_000:
            raise ValueError("limit must be an integer between 1 and 10000")
        self.registry.schema.require_object_type(object_type)
        rows = []
        for obj in self.registry.objects.values():
            if obj.type != object_type:
                continue
            visible = self.policies.read_object(principal, obj)
            if visible is not None:
                rows.append({"id": obj.id, "type": obj.type, "properties": visible})
                if len(rows) >= limit:
                    break
        return rows


def register_action_lineage(graph, actions: Iterable[ActionType], *, actor: str = "actions"):
    """Record ``action:<name> -writes-> field:<Type.prop>`` edges in a LineageGraph."""
    from .ontology_lineage import node_id

    for action in actions:
        aid = graph.add_node("action", action.name, description=action.description, actor=actor, _sync=False)
        for prop in action.written_columns():
            fid = graph.add_node("field", f"{action.object_type}.{prop}", actor=actor, _sync=False)
            graph.add_edge(aid, fid, "writes", actor=actor, _sync=False)
        if action.link is not None:
            graph.add_edge(aid, node_id("object", action.object_type), "writes", actor=actor, _sync=False)
    graph._sync()
    return graph


__all__ = [
    "ActionEngine",
    "ActionError",
    "ActionParam",
    "ActionResult",
    "ActionType",
    "AuditLog",
    "AuditLogError",
    "GENESIS_HASH",
    "LinkEdit",
    "PolicyDecision",
    "PolicyRule",
    "PolicySet",
    "Principal",
    "PROPERTY_TYPES",
    "register_action_lineage",
]
