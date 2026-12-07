"""Strict FCStd persistence for operation-level tooling assignments."""
from __future__ import annotations

from .bend_tool_assignments import (
    BendToolAssignment,
    BendToolAssignmentBook,
    ToolAssignmentMode,
    ToolAssignmentStatus,
)


def encode_tool_assignments(book, operations):
    if not isinstance(book, BendToolAssignmentBook):
        raise ValueError("Invalid operation tooling assignment book")
    expected = {
        str(op.operation_id): str(op.bend_id)
        for op in operations
    }
    records = []
    for assignment in book:
        if expected.get(assignment.operation_id) != assignment.bend_id:
            raise ValueError(
                "Tool assignment refers to an obsolete or mismatched operation: "
                + assignment.operation_id
            )
        records.append(assignment.to_dict())
    # New rows are represented explicitly, even before a tool pair is resolved.
    existing = {item["operation_id"] for item in records}
    for operation_id, bend_id in expected.items():
        if operation_id not in existing:
            records.append(BendToolAssignment(operation_id, bend_id).to_dict())
    return {
        "version": 1,
        "assignments": sorted(records, key=lambda item: item["operation_id"]),
    }


def decode_tool_assignments(payload, operations, *, legacy_punch_id=None,
                            legacy_die_id=None):
    expected = {
        str(op.operation_id): str(op.bend_id)
        for op in operations
    }
    if payload is None:
        # Legacy FCStd documents only stored one global pair. Preserve it as
        # an AUTO starting point for every operation, never as a verified pair.
        defaults = []
        for operation_id, bend_id in expected.items():
            defaults.append(BendToolAssignment(
                operation_id=operation_id,
                bend_id=bend_id,
                mode=ToolAssignmentMode.AUTO,
                punch_tool_id=legacy_punch_id,
                die_tool_id=legacy_die_id,
                status=ToolAssignmentStatus.PENDING,
                reason="Inherited from legacy global tooling; recheck required.",
            ))
        return BendToolAssignmentBook(defaults)

    if not isinstance(payload, dict) or set(payload) != {"version", "assignments"}:
        raise ValueError("Invalid operation tooling assignment payload")
    if type(payload["version"]) is not int or payload["version"] != 1:
        raise ValueError("Unsupported operation tooling assignment version")
    records = payload["assignments"]
    if not isinstance(records, list) or len(records) > 2000:
        raise ValueError("Invalid operation tooling assignment records")
    book = BendToolAssignmentBook()
    seen = set()
    for data in records:
        assignment = BendToolAssignment.from_dict(data)
        if assignment.operation_id in seen:
            raise ValueError("Duplicate operation tooling assignment")
        seen.add(assignment.operation_id)
        if expected.get(assignment.operation_id) != assignment.bend_id:
            raise ValueError(
                "Operation tooling assignment does not match the current plan: "
                + assignment.operation_id
            )
        if assignment.mode is ToolAssignmentMode.MANUAL and not assignment.has_pair:
            raise ValueError("Manual tooling assignment requires a punch and a die")
        book.set(assignment)
    # Missing records are new operations. Do not silently inherit another
    # row's manually pinned pair during document restore.
    for operation_id, bend_id in expected.items():
        if book.get(operation_id) is None:
            book.set(BendToolAssignment(operation_id, bend_id))
    return book
