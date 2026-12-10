"""Build the shared press-cycle tooling layout from per-operation assignments."""
from __future__ import annotations

from copy import copy
from dataclasses import replace
from hashlib import sha256
import json
from math import dist

from .press_cycle import PressCycleController, PressCycleError
from .bend_tool_assignments import ToolAssignmentStatus
from .tooling_25d import ToolKind, ValidationStatus
from .tooling_assembly import ToolAssembly


def _profile(profiles, kind, tool_id):
    try:
        profile = profiles[(kind, tool_id)]
    except KeyError as exc:
        raise PressCycleError(
            f"Missing {kind} profile for assigned tool '{tool_id}'"
        ) from exc
    expected = ToolKind.PUNCH if kind == "punch" else ToolKind.DIE
    if profile.kind is not expected:
        raise PressCycleError(
            f"Assigned tool '{tool_id}' is not a {expected.value} profile"
        )
    if profile.validation_status is ValidationStatus.INVALID:
        raise PressCycleError(
            f"Assigned tool '{tool_id}' has INVALID profile status"
        )
    return profile


def tooling_for_operation(base_tooling, assignment, profiles):
    """Create an isolated 2.5D setup for one operation without mutating global tooling."""
    if assignment is None or not assignment.has_pair:
        operation = getattr(assignment, "operation_id", "unknown")
        raise PressCycleError(f"{operation}: punch and die are not both assigned")

    punch = _profile(profiles, "punch", assignment.punch_tool_id)
    die = _profile(profiles, "die", assignment.die_tool_id)
    punch = replace(
        punch, punch_reversed=bool(assignment.punch_reversed),
    )
    same_pair = (
        getattr(getattr(base_tooling, "punch", None), "tool_id", None)
        == assignment.punch_tool_id
        and getattr(getattr(base_tooling, "die", None), "tool_id", None)
        == assignment.die_tool_id
    )

    tooling = copy(base_tooling)
    tooling.select_punch(punch)
    tooling.select_die(die)
    if assignment.segment_plan is not None:
        segment_plan = assignment.segment_plan
        if segment_plan.get("status") != "ASSEMBLY_CANDIDATE_UNVERIFIED":
            raise PressCycleError(
                f"{assignment.operation_id}: segment plan is not a valid assembly candidate"
            )
        clamp_plan = segment_plan.get("clamps")
        if not isinstance(clamp_plan, dict):
            raise PressCycleError(
                f"{assignment.operation_id}: segment plan has no clamp layout"
            )
        if clamp_plan.get("proposed_reposition"):
            raise PressCycleError(
                f"{assignment.operation_id}: segment plan requires unconfirmed clamp repositioning"
            )
        length_mode = segment_plan.get("continuous_length_mode")
        if tooling.match_active_bend_length:
            if (
                segment_plan.get("layout_mode") != "CONTINUOUS_TOOL_LENGTH"
                or length_mode != "VIRTUAL_ACTIVE_BEND"
            ):
                raise PressCycleError(
                    f"{assignment.operation_id}: tooling plan was not built for "
                    "virtual active-bend length"
                )
            tooling.tool_assembly = None
            tooling.punch_section_offsets_xm = ()
            tooling.die_section_offsets_xm = ()
        else:
            if length_mode == "VIRTUAL_ACTIVE_BEND":
                raise PressCycleError(
                    f"{assignment.operation_id}: virtual-length tooling plan cannot be "
                    "used with physical tool length"
                )
            try:
                tooling.tool_assembly = ToolAssembly.from_plan(segment_plan)
            except (KeyError, TypeError, ValueError) as exc:
                raise PressCycleError(
                    f"{assignment.operation_id}: invalid pair-specific segment plan: {exc}"
                ) from exc
            tooling.punch_section_offsets_xm = ()
            tooling.die_section_offsets_xm = ()
    elif same_pair:
        tooling.tool_assembly = getattr(base_tooling, "tool_assembly", None)
        tooling.punch_section_offsets_xm = tuple(
            getattr(base_tooling, "punch_section_offsets_xm", ())
        )
        tooling.die_section_offsets_xm = tuple(
            getattr(base_tooling, "die_section_offsets_xm", ())
        )
    else:
        # Segment stock and physical sections belong to a specific pair.
        # Never carry them across a per-operation tool change.
        tooling.tool_assembly = None
        tooling.punch_section_offsets_xm = ()
        tooling.die_section_offsets_xm = ()
    tooling.sheet_bottom_z_mm = 0.0
    return tooling


def operation_tooling_identity(assignment, profiles):
    """Stable identity for collision-cache keys and evidence invalidation."""
    if assignment is None or not assignment.has_pair:
        raise PressCycleError("Cannot fingerprint an unresolved operation tooling pair")
    punch = _profile(profiles, "punch", assignment.punch_tool_id)
    die = _profile(profiles, "die", assignment.die_tool_id)
    payload = {
        "operation_id": assignment.operation_id,
        "punch": punch.to_dict(),
        "punch_reversed": bool(assignment.punch_reversed),
        "die": die.to_dict(),
        "segment_plan": assignment.segment_plan,
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def build_operation_tool_cycle(
    sequence, base_tooling, assignment_book, profiles,
    orientations, vertices, config, *,
    cross_sections_by_operation=None, clearance_mm=None,
    bend_zones_by_operation=None,
):
    """Build one existing PressCycleController with an isolated setup per operation."""
    operations = tuple(sequence.operation_steps)
    if not operations:
        raise PressCycleError("No operations")
    layouts = []
    resolved = {}
    identities = {}
    for operation in operations:
        assignment = assignment_book.get(operation.operation_id)
        if assignment is None or assignment.bend_id != operation.bend_id:
            raise PressCycleError(
                f"{operation.operation_id}: missing or mismatched tooling assignment"
            )
        if assignment.status is ToolAssignmentStatus.INCOMPATIBLE:
            raise PressCycleError(
                f"{operation.operation_id}: assigned punch/die pair is marked incompatible"
            )
        tooling = tooling_for_operation(base_tooling, assignment, profiles)
        if cross_sections_by_operation is not None:
            section = cross_sections_by_operation.get(operation.operation_id)
            if not isinstance(section, dict) or section.get("bend_id") != operation.bend_id:
                raise PressCycleError(
                    f"{operation.operation_id}: operation-specific cross-section is unavailable or mismatched"
                )
            if clearance_mm is None:
                raise PressCycleError(
                    "clearance_mm is required for operation-specific tooling alignment"
                )
            tooling.align_to_cross_section(
                section,
                clearance_mm=float(clearance_mm),
                bend_id=operation.bend_id,
                bend_zone=(bend_zones_by_operation or {}).get(operation.operation_id),
            )
        if tooling.match_active_bend_length:
            bend = sequence.fold_state.bends[operation.bend_id]
            tooling.set_match_active_bend_length(
                True, dist(*bend.axis_xyz),
            )
        identity = operation_tooling_identity(assignment, profiles)
        if assignment.tooling_identity and assignment.tooling_identity != identity:
            assignment = replace(
                assignment,
                status=ToolAssignmentStatus.PENDING,
                reason="Tool library geometry changed; collision review must be repeated.",
                tooling_identity="",
            )
            assignment_book.set(assignment)
        layouts.append((tooling, 0.0))
        resolved[operation.operation_id] = assignment
        identities[operation.operation_id] = identity
    cycle = PressCycleController(
        sequence_controller=sequence,
        tooling_setup=layouts[0][0],
        config=config,
        follow_sheet_contact_preview=True,
        animate_workpiece_transfer=True,
        operation_setup=tuple(layouts),
    )
    cycle.loading_orientation_by_bend = dict(orientations or {})
    cycle.loading_rear_frame_for_step = lambda _index: vertices
    cycle.operation_tooling_assignments = resolved
    cycle.operation_tooling_identities = identities
    return cycle, identities



def build_operation_cross_sections(fold_state, operations, panel_vertices_xy, *, segments=16):
    """Build bend-keyed section geometry from one immutable fold-state snapshot.

    Staged operations that share a physical bend intentionally share its
    geometric section, but each operation receives its own keyed record and
    is validated against its bend ID by build_candidate_tooling_map.
    """
    operations = tuple(operations)
    sections = {}
    zones = {}
    for operation in operations:
        operation_id = str(operation.operation_id)
        bend_id = str(operation.bend_id)
        if operation_id in sections:
            raise PressCycleError(
                f"{operation_id}: duplicate operation in cross-section request"
            )
        if bend_id not in fold_state.bends:
            raise PressCycleError(
                f"{operation_id}: physical bend {bend_id} is unavailable"
            )
        try:
            section = fold_state.cross_section_2d(
                bend_id, panel_vertices_xy, segments=segments,
            )
        except Exception as exc:
            raise PressCycleError(
                f"{operation_id}: cannot build cross-section for bend {bend_id}: {exc}"
            ) from exc
        if not isinstance(section, dict) or section.get("bend_id") != bend_id:
            raise PressCycleError(
                f"{operation_id}: cross-section provider returned the wrong bend"
            )
        if not section.get("neutral_curve"):
            raise PressCycleError(
                f"{operation_id}: bend {bend_id} has no neutral cross-section curve"
            )
        sections[operation_id] = section
        zones[operation_id] = getattr(fold_state.bends[bend_id], "bend_zone", None)
    if set(sections) != {str(op.operation_id) for op in operations}:
        raise PressCycleError("Operation cross-section map is incomplete")
    return sections, zones


def build_candidate_tooling_map(
    operations,
    candidate_by_operation,
    assignment_book,
    base_tooling,
    profiles,
    *,
    cross_sections_by_operation=None,
    clearance_mm=None,
    bend_zones_by_operation=None,
):
    """Build isolated ToolingSetup2D instances for a complete FAST candidate map.

    AUTO rows use the candidate's own pair and segment plan. MANUAL rows are
    checked against the pinned assignment and use that assignment unchanged.
    When cross-sections are supplied, every setup is independently aligned to
    its operation's bend section; a missing section is a hard error rather than
    silently reusing the active bend's alignment. The returned mapping is
    suitable for FAST proxy search and sampled 2D screening; it does not itself
    constitute collision evidence.
    """
    operations = tuple(operations)
    expected = {str(operation.operation_id) for operation in operations}
    if len(expected) != len(operations):
        raise PressCycleError("Duplicate operation IDs in candidate tooling map")
    supplied = dict(candidate_by_operation or {})
    if set(supplied) != expected:
        raise PressCycleError("Candidate tooling map must cover every operation exactly")

    setups = {}
    for operation in operations:
        operation_id = str(operation.operation_id)
        assignment = assignment_book.get(operation_id)
        candidate = supplied[operation_id]
        if assignment is None or assignment.bend_id != operation.bend_id:
            raise PressCycleError(
                f"{operation_id}: missing or mismatched operation assignment"
            )
        if assignment.status is ToolAssignmentStatus.INCOMPATIBLE:
            raise PressCycleError(
                f"{operation_id}: MANUAL or existing tooling assignment is marked incompatible"
            )
        if getattr(candidate, "operation_id", None) != operation_id:
            raise PressCycleError(
                f"{operation_id}: candidate operation identity mismatch"
            )
        if assignment.is_manual:
            if assignment.tooling_identity:
                current_identity = operation_tooling_identity(assignment, profiles)
                if current_identity != assignment.tooling_identity:
                    raise PressCycleError(
                        f"{operation_id}: MANUAL tooling geometry changed; "
                        "recheck its segment plan before FAST review"
                    )
            if (
                assignment.punch_tool_id != candidate.punch_tool_id
                or assignment.die_tool_id != candidate.die_tool_id
                or assignment.punch_reversed != candidate.punch_reversed
            ):
                raise PressCycleError(
                    f"{operation_id}: candidate attempts to change MANUAL tooling"
                )
            resolved = assignment
        else:
            plan = getattr(getattr(candidate, "payload", None), "plan", None)
            if not isinstance(plan, dict):
                raise PressCycleError(
                    f"{operation_id}: AUTO candidate has no segment plan"
                )
            resolved = assignment.with_resolution(
                candidate.punch_tool_id,
                candidate.die_tool_id,
                status=ToolAssignmentStatus.PENDING,
                reason="Temporary FAST candidate setup; not yet applied.",
                punch_reversed=candidate.punch_reversed,
                segment_plan=plan,
            )
        tooling = tooling_for_operation(base_tooling, resolved, profiles)
        if cross_sections_by_operation is not None:
            if operation_id not in cross_sections_by_operation:
                raise PressCycleError(
                    f"{operation_id}: operation-specific cross-section is unavailable"
                )
            section = cross_sections_by_operation[operation_id]
            if not isinstance(section, dict) or section.get("bend_id") != operation.bend_id:
                raise PressCycleError(
                    f"{operation_id}: cross-section does not match the assigned bend"
                )
            if clearance_mm is None:
                raise PressCycleError(
                    "clearance_mm is required when aligning operation-specific tooling"
                )
            bend_zone = (bend_zones_by_operation or {}).get(operation_id)
            tooling.align_to_cross_section(
                section,
                clearance_mm=float(clearance_mm),
                bend_id=operation.bend_id,
                bend_zone=bend_zone,
            )
        setups[operation_id] = tooling
    return setups
