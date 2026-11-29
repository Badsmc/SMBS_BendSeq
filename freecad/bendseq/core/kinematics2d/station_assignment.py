"""Rank station assignments for the current operation order."""
from dataclasses import dataclass, replace

from .coupled_kinematics_2d import CoupledAirBendingKinematics
from .machine_pose_solver import loading_fold_state
from .mounted_station_preview import tooling_for_station
from .station_pose import resolve_station_poses


@dataclass(frozen=True)
class StationAssignmentPlan:
    setup: object
    station_changes: int
    travel_mm: float
    rejected: tuple
    evidence: str = "GEOMETRY_AND_DECLARED_LIMITS_ONLY"


def station_operation_midpoint(setup, operation, station, tooling, state, orientations, vertices):
    zone = state.bends[operation.bend_id].bend_zone
    if zone is None:
        raise ValueError("missing bend zone")
    limits = station.limits
    for actual, limit, label in (
        (zone.thickness_mm, limits.max_thickness_mm, "sheet thickness"),
        (abs(operation.target_angle_deg), limits.max_angle_deg, "bend angle"),
        (-zone.inner_radius_mm, -limits.min_inner_radius_mm
         if limits.min_inner_radius_mm is not None else None, "inside radius"),
    ):
        if limit is not None and actual > limit + 1e-7:
            raise ValueError(f"{label} exceeds station limits")
    kinematics = CoupledAirBendingKinematics.from_tooling_and_fold_state(
        tooling, state, operation.bend_id,
    )
    if kinematics.tooling_status != "VERIFIED":
        raise ValueError("forming datums missing for this tool pair")
    kinematics.stroke_for_angle(abs(operation.target_angle_deg))
    poses = resolve_station_poses(
        setup, (operation,), orientations, state, phase="APPROACH",
        support_plane_zm=zone.outer_radius_mm, rear_panel_vertices_xy=vertices,
    )
    if not poses:
        raise ValueError("station does not cover the bend span")
    return poses[0].midpoint_xm


def suggest_station_assignments(setup, source, profiles, orientations, vertices):
    """Minimize station changes, then longitudinal travel; respect manual pins.

    Keep the cheapest prefix per current station. No sequence permutations or
    collision tests are performed. Missing technology parameters remain unknown.
    """
    steps = tuple(source.operation_steps)
    if not steps:
        raise ValueError("No station operations to assign")
    orientations = {
        op.operation_id: orientations.get(op.operation_id, orientations.get(op.bend_id))
        for op in steps
    }
    base = replace(setup, assignments=())
    current = {}
    rejected = []
    tools = {}
    for index, op in enumerate(steps):
        state = loading_fold_state(source.fold_state, steps, (1 << index) - 1)
        pin = setup.assigned_station(op.operation_id)
        next_costs = {}
        for station in setup.stations:
            sid = station.station_id
            if not station.enabled or (pin is not None and station != pin):
                continue
            try:
                if sid not in tools:
                    tools[sid] = tooling_for_station(station, profiles)
                probe = replace(base, assignments=((op.operation_id, sid),))
                midpoint = station_operation_midpoint(
                    probe, op, station, tools[sid], state, orientations, vertices,
                )
            except (KeyError, ValueError, RuntimeError, AttributeError) as exc:
                rejected.append((op.operation_id, sid, str(exc)))
                continue
            cost = min(
                ((changes + (previous != sid), travel + abs(x - midpoint), (*path, sid))
                 for previous, (changes, travel, path, x) in current.items()),
                default=(0, 0.0, (sid,)),
            )
            next_costs[sid] = (*cost, midpoint)
        if not next_costs:
            reasons = "; ".join(f"{sid}: {why}" for operation, sid, why in rejected
                                if operation == op.operation_id)
            raise ValueError(f"{op.operation_id}: no compatible station" + (f" ({reasons})" if reasons else ""))
        current = next_costs
    changes, travel, path, _ = min(current.values())
    plan = replace(setup, assignments=tuple((op.operation_id, sid) for op, sid in zip(steps, path)))
    return StationAssignmentPlan(plan, changes, travel, tuple(rejected))
