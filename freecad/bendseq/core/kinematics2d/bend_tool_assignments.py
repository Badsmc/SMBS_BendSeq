"""Authoritative per-operation punch/die assignments.

The book is keyed by stable operation IDs so staged operations can carry
independent tooling without coupling assignments to row numbers or bend order.
This module is deliberately FreeCAD/Qt independent.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from enum import Enum
from typing import Iterable, Mapping


SCHEMA_VERSION = "smbs.operation_tool_assignments.v1"


class ToolAssignmentMode(str, Enum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"


class ToolAssignmentStatus(str, Enum):
    PENDING = "PENDING"
    RESOLVED = "RESOLVED"
    INCOMPATIBLE = "INCOMPATIBLE"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True)
class BendToolAssignment:
    operation_id: str
    bend_id: str
    mode: ToolAssignmentMode = ToolAssignmentMode.AUTO
    punch_tool_id: str | None = None
    die_tool_id: str | None = None
    status: ToolAssignmentStatus = ToolAssignmentStatus.PENDING
    reason: str = ""
    tooling_identity: str = ""
    punch_reversed: bool = False
    segment_plan: dict | None = None

    def __post_init__(self) -> None:
        operation_id = str(self.operation_id).strip()
        bend_id = str(self.bend_id).strip()
        if not operation_id or not bend_id:
            raise ValueError("A tooling assignment requires operation_id and bend_id.")
        object.__setattr__(self, "operation_id", operation_id)
        object.__setattr__(self, "bend_id", bend_id)
        object.__setattr__(self, "mode", ToolAssignmentMode(self.mode))
        object.__setattr__(self, "status", ToolAssignmentStatus(self.status))
        for name in ("punch_tool_id", "die_tool_id"):
            value = getattr(self, name)
            value = str(value).strip() if value is not None else ""
            object.__setattr__(self, name, value or None)
        object.__setattr__(self, "reason", str(self.reason or ""))
        object.__setattr__(self, "tooling_identity", str(self.tooling_identity or ""))
        if self.segment_plan is not None:
            if not isinstance(self.segment_plan, Mapping):
                raise ValueError("segment_plan must be a mapping")
            try:
                normalized_plan = json.loads(json.dumps(
                    dict(self.segment_plan), allow_nan=False, sort_keys=True,
                ))
            except (TypeError, ValueError) as exc:
                raise ValueError("segment_plan must contain finite JSON data") from exc
            object.__setattr__(self, "segment_plan", normalized_plan)
        if type(self.punch_reversed) is not bool:
            raise ValueError("punch_reversed must be a boolean.")
        object.__setattr__(self, "punch_reversed", self.punch_reversed)

    @property
    def has_pair(self) -> bool:
        return bool(self.punch_tool_id and self.die_tool_id)

    @property
    def is_manual(self) -> bool:
        return self.mode is ToolAssignmentMode.MANUAL

    def with_resolution(
        self,
        punch_tool_id: str | None,
        die_tool_id: str | None,
        *,
        status: ToolAssignmentStatus = ToolAssignmentStatus.RESOLVED,
        reason: str = "",
        tooling_identity: str = "",
        punch_reversed: bool | None = None,
        segment_plan: Mapping | None = None,
    ) -> "BendToolAssignment":
        if self.is_manual:
            raise ValueError("Automatic resolution cannot overwrite a MANUAL assignment.")
        return replace(
            self,
            punch_tool_id=punch_tool_id,
            die_tool_id=die_tool_id,
            status=status,
            reason=reason,
            tooling_identity=tooling_identity,
            punch_reversed=(
                self.punch_reversed if punch_reversed is None else punch_reversed
            ),
            segment_plan=(dict(segment_plan) if segment_plan is not None else None),
        )

    def with_manual_pair(
        self, punch_tool_id: str, die_tool_id: str, *, punch_reversed: bool = False,
    ) -> "BendToolAssignment":
        if not str(punch_tool_id or "").strip() or not str(die_tool_id or "").strip():
            raise ValueError("Manual mode requires both a punch and a die.")
        return replace(
            self,
            mode=ToolAssignmentMode.MANUAL,
            punch_tool_id=punch_tool_id,
            die_tool_id=die_tool_id,
            status=ToolAssignmentStatus.PENDING,
            reason="",
            tooling_identity="",
            punch_reversed=punch_reversed,
            segment_plan=None,
        )

    def with_manual_tool(
        self, kind: str, tool_id: str | None, *, punch_reversed: bool | None = None,
    ) -> "BendToolAssignment":
        """Pin or clear one tool component while the operator edits a pair."""
        normalized = str(kind).strip().lower()
        if normalized not in ("punch", "die"):
            raise ValueError("Manual tool kind must be 'punch' or 'die'.")
        value = str(tool_id).strip() if tool_id is not None else ""
        return replace(
            self,
            mode=ToolAssignmentMode.MANUAL,
            punch_tool_id=(value or None) if normalized == "punch" else self.punch_tool_id,
            die_tool_id=(value or None) if normalized == "die" else self.die_tool_id,
            status=ToolAssignmentStatus.PENDING,
            reason="Manual tooling edited; compatibility and collision review required.",
            tooling_identity="",
            punch_reversed=(
                self.punch_reversed if punch_reversed is None
                else punch_reversed
            ) if normalized == "punch" else self.punch_reversed,
            segment_plan=None,
        )

    def with_manual_mode(self) -> "BendToolAssignment":
        return replace(
            self,
            mode=ToolAssignmentMode.MANUAL,
            status=ToolAssignmentStatus.PENDING,
            reason="Manual tooling assignment requires compatibility review.",
            tooling_identity="",
        )

    def use_automatic(self) -> "BendToolAssignment":
        return replace(
            self,
            mode=ToolAssignmentMode.AUTO,
            punch_tool_id=None,
            die_tool_id=None,
            status=ToolAssignmentStatus.PENDING,
            reason="",
            tooling_identity="",
            punch_reversed=False,
            segment_plan=None,
        )

    def to_dict(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "bend_id": self.bend_id,
            "mode": self.mode.value,
            "punch_tool_id": self.punch_tool_id,
            "die_tool_id": self.die_tool_id,
            "status": self.status.value,
            "reason": self.reason,
            "tooling_identity": self.tooling_identity,
            "punch_reversed": self.punch_reversed,
            "segment_plan": self.segment_plan,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> "BendToolAssignment":
        if not isinstance(data, Mapping):
            raise ValueError("Tool assignment record must be a mapping.")
        return cls(
            operation_id=data.get("operation_id", ""),
            bend_id=data.get("bend_id", ""),
            mode=data.get("mode", ToolAssignmentMode.AUTO.value),
            punch_tool_id=data.get("punch_tool_id"),
            die_tool_id=data.get("die_tool_id"),
            status=data.get("status", ToolAssignmentStatus.PENDING.value),
            reason=data.get("reason", ""),
            tooling_identity=data.get("tooling_identity", ""),
            punch_reversed=data.get("punch_reversed", False),
            segment_plan=data.get("segment_plan"),
        )


class BendToolAssignmentBook:
    """Mutable operation-keyed assignment registry with deterministic migration."""

    def __init__(self, assignments: Iterable[BendToolAssignment] = ()) -> None:
        self._assignments: dict[str, BendToolAssignment] = {}
        for assignment in assignments:
            self.set(assignment)

    def __len__(self) -> int:
        return len(self._assignments)

    def __iter__(self):
        return iter(self._assignments.values())

    def get(self, operation_id: str) -> BendToolAssignment | None:
        return self._assignments.get(str(operation_id))

    def for_operation(self, operation_id: str, bend_id: str) -> BendToolAssignment:
        operation_id = str(operation_id)
        existing = self.get(operation_id)
        if existing is not None:
            if existing.bend_id != str(bend_id):
                raise ValueError("Operation ID is already assigned to a different bend.")
            return existing
        return BendToolAssignment(operation_id=operation_id, bend_id=str(bend_id))

    def set(self, assignment: BendToolAssignment) -> None:
        if not isinstance(assignment, BendToolAssignment):
            raise TypeError("assignment must be a BendToolAssignment.")
        self._assignments[assignment.operation_id] = assignment

    def remove(self, operation_id: str) -> None:
        self._assignments.pop(str(operation_id), None)

    def reconcile(self, operations: Iterable[object]) -> tuple[BendToolAssignment, ...]:
        """Match current operations by ID; prune removed rows.

        A newly-created staged operation inherits an existing physical bend's
        assignment only when exactly one prior assignment exists for that bend.
        Ambiguous split operations start AUTO rather than guessing.
        """
        operations = tuple(operations)
        previous = tuple(self._assignments.values())
        by_bend: dict[str, list[BendToolAssignment]] = {}
        for assignment in previous:
            by_bend.setdefault(assignment.bend_id, []).append(assignment)

        reconciled = {}
        for operation in operations:
            operation_id = str(operation.operation_id)
            bend_id = str(operation.bend_id)
            exact = self._assignments.get(operation_id)
            if exact is not None:
                if exact.bend_id != bend_id:
                    raise ValueError("Operation ID is already assigned to a different bend.")
                assignment = exact
            else:
                inherited = by_bend.get(bend_id, ())
                if len(inherited) == 1:
                    assignment = replace(inherited[0], operation_id=operation_id)
                else:
                    assignment = BendToolAssignment(operation_id, bend_id)
            reconciled[operation_id] = assignment

        self._assignments = reconciled
        return tuple(reconciled[str(op.operation_id)] for op in operations)

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "assignments": [
                self._assignments[key].to_dict()
                for key in sorted(self._assignments)
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping | None) -> "BendToolAssignmentBook":
        if not data:
            return cls()
        if not isinstance(data, Mapping):
            raise ValueError("Tool assignment book must be a mapping.")
        version = data.get("schema_version", SCHEMA_VERSION)
        if version != SCHEMA_VERSION:
            raise ValueError("Unsupported tool assignment schema: " + str(version))
        records = data.get("assignments", ())
        if not isinstance(records, (list, tuple)):
            raise ValueError("Tool assignment records must be a list.")
        return cls(BendToolAssignment.from_dict(item) for item in records)
