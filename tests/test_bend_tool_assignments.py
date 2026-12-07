from types import SimpleNamespace

import pytest

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment,
    BendToolAssignmentBook,
    ToolAssignmentMode,
    ToolAssignmentStatus,
)


def test_assignment_round_trip_preserves_mode_and_tool_ids():
    source = BendToolAssignment(
        "B03.1", "B03", ToolAssignmentMode.MANUAL,
        "PUNCH_A", "DIE_B", ToolAssignmentStatus.UNVERIFIED,
        "native geometry is incomplete", "library:123",
    )
    restored = BendToolAssignment.from_dict(source.to_dict())
    assert restored == source
    assert restored.has_pair
    assert restored.is_manual


def test_manual_pair_requires_both_tools():
    assignment = BendToolAssignment("B01", "B01")
    with pytest.raises(ValueError, match="both a punch and a die"):
        assignment.with_manual_pair("PUNCH_A", "")


def test_auto_resolution_cannot_overwrite_manual_assignment():
    assignment = BendToolAssignment("B01", "B01").with_manual_pair(
        "PUNCH_A", "DIE_A"
    )
    with pytest.raises(ValueError, match="MANUAL"):
        assignment.with_resolution("PUNCH_B", "DIE_B")


def test_auto_assignment_can_store_resolved_pair_and_identity():
    assignment = BendToolAssignment("B01", "B01").with_resolution(
        "PUNCH_A", "DIE_A",
        status=ToolAssignmentStatus.UNVERIFIED,
        reason="sampled review incomplete",
        tooling_identity="catalog:abc",
    )
    assert assignment.mode is ToolAssignmentMode.AUTO
    assert assignment.punch_tool_id == "PUNCH_A"
    assert assignment.die_tool_id == "DIE_A"
    assert assignment.status is ToolAssignmentStatus.UNVERIFIED
    assert assignment.tooling_identity == "catalog:abc"


def test_reconcile_preserves_exact_operation_ids_and_prunes_removed_rows():
    book = BendToolAssignmentBook((
        BendToolAssignment("B01", "B01").with_manual_pair("P1", "D1"),
        BendToolAssignment("B02", "B02"),
    ))
    operations = (
        SimpleNamespace(operation_id="B01", bend_id="B01"),
        SimpleNamespace(operation_id="B03", bend_id="B03"),
    )
    result = book.reconcile(operations)
    assert [item.operation_id for item in result] == ["B01", "B03"]
    assert result[0].is_manual
    assert result[0].punch_tool_id == "P1"
    assert book.get("B02") is None


def test_new_staged_operation_inherits_only_unambiguous_physical_bend_assignment():
    book = BendToolAssignmentBook((
        BendToolAssignment("B07", "B07").with_manual_pair("P7", "D7"),
    ))
    operations = (
        SimpleNamespace(operation_id="B07.1", bend_id="B07"),
        SimpleNamespace(operation_id="B07.2", bend_id="B07"),
    )
    first = book.reconcile(operations)
    assert all(item.is_manual for item in first)
    assert all(item.punch_tool_id == "P7" for item in first)

    ambiguous = BendToolAssignmentBook((
        BendToolAssignment("B07.1", "B07").with_manual_pair("P1", "D1"),
        BendToolAssignment("B07.2", "B07").with_manual_pair("P2", "D2"),
    ))
    added = ambiguous.reconcile((
        SimpleNamespace(operation_id="B07.3", bend_id="B07"),
    ))[0]
    assert added.mode is ToolAssignmentMode.AUTO
    assert added.punch_tool_id is None
    assert added.die_tool_id is None


def test_assignment_book_round_trip_is_stable():
    book = BendToolAssignmentBook((
        BendToolAssignment("B02", "B02"),
        BendToolAssignment("B01", "B01").with_manual_pair("P1", "D1"),
    ))
    payload = book.to_dict()
    restored = BendToolAssignmentBook.from_dict(payload)
    assert restored.to_dict() == payload


def test_duplicate_operation_id_replaces_existing_record():
    book = BendToolAssignmentBook((BendToolAssignment("B01", "B01"),))
    book.set(BendToolAssignment("B01", "B01").with_manual_pair("P2", "D2"))
    assert len(book) == 1
    assert book.get("B01").punch_tool_id == "P2"
