"""Single machine-space pose contract for FAST, Stage B and 3D playback.

All consumers must use the same deterministic phase-to-pose rule and the
same WorkpiecePlacement3D solver. This module does NOT invent a ram stroke:
the caller must supply the actual/sampled support-plane height from its
kinematics model. That input, the sheet angles and the loading orientation
must agree before claiming that two screenshots/checks represent the same
machine setup.

Only proper rigid transforms are returned (det=+1); geometry, bend signs,
panel ownership and tooling are never mutated here.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from .workpiece_placement_3d import PlacementTransform3D, WorkpiecePlacement3D


# APPROACH and LOAD_TO_GAUGE hold the fixed flange in the initial
# machine loading plane. A forming fold rotates around the actual bend
# bisector, keeping the existing finite-radius arc center at the tool axis.
# Historical end-of-cycle labels share the formed-bend pose.
_FLAT_LOADING_PHASES = frozenset((
    "LOAD_TO_GAUGE", "APPROACH", "CONTACT",
))
_BISECTOR_PHASES = frozenset((
    "SETUP", "BENDING", "BOTTOM", "RETRACT", "STEP_COMPLETE",
    "COMPLETED", "BEND_ONLY", "NATIVE_SAMPLE", "TRANSFER_TARGET",
))
_SUPPORTED_PHASES = _FLAT_LOADING_PHASES | _BISECTOR_PHASES | {"UNALIGNED"}


@dataclass(frozen=True)
class MachinePoseFrame:
    """Resolved machine pose plus reproducible placement inputs.

    This is a geometrical frame, not a 3D clearance or force certificate.
    """
    placement: PlacementTransform3D
    bend_id: str
    phase: str
    signed_angle_deg: float
    support_plane_zm: float
    reverse_axis: bool
    desired_midpoint_xm: float
    rear_frame_applied: bool
    align_bisector: bool

    def diagnostics(self) -> dict:
        return {
            "bend_id": self.bend_id,
            "phase": self.phase,
            "signed_angle_deg": self.signed_angle_deg,
            "support_plane_zm": self.support_plane_zm,
            "reverse_axis": self.reverse_axis,
            "desired_midpoint_xm": self.desired_midpoint_xm,
            "rear_frame_applied": self.rear_frame_applied,
            "align_bisector": self.align_bisector,
            "rotation": [list(row) for row in self.placement.rotation],
            "translation": list(self.placement.translation),
            "evidence": "RIGID_MACHINE_PLACEMENT_NOT_COLLISION_VERIFIED",
        }


def compute_machine_pose_frame(
    fold_state,
    bend_id: str,
    *,
    phase: str,
    support_plane_zm: float,
    reverse_axis: bool = False,
    rear_panel_vertices_xy=None,
    desired_midpoint_xm: float = 0.0,
) -> MachinePoseFrame:
    """Compute the common 2.5D/3D rigid sheet-to-machine placement.

    A phase is mandatory. Do not let FAST and the viewer each choose
    align_bisector differently for the *same* named phase.
    """
    name = str(getattr(phase, "value", phase)).upper()
    if name not in _SUPPORTED_PHASES:
        raise ValueError("unsupported_machine_pose_phase:" + name)
    bend = fold_state.bends[bend_id]
    # Some callers still support a legacy unfolded/no-coupling preview.
    # Runtime FoldState owns the angle; a minimal synthetic state may not.
    signed_angle_deg = float(getattr(fold_state, "angles", {}).get(bend_id, 0.0))
    z = float(support_plane_zm)
    x = float(desired_midpoint_xm)
    if not all(isfinite(v) for v in (signed_angle_deg, z, x)):
        raise ValueError("nonfinite_machine_pose_inputs")
    if type(reverse_axis) is not bool:
        raise ValueError("reverse_axis_must_be_bool")
    # A returned, partly formed flange must land in the same orientation
    # at transfer end, initial contact and the first forming sample.
    bisector = name in _BISECTOR_PHASES or (
        name in _FLAT_LOADING_PHASES and abs(signed_angle_deg) > 1e-8)
    pose = WorkpiecePlacement3D.compute_placement(
        fold_state,
        bend_id,
        desired_midpoint_xm=x,
        support_plane_zm=z,
        align_bisector=bisector,
        align_bend_arc_center=name != "UNALIGNED",
        reverse_axis=reverse_axis,
        rear_panel_vertices_xy=rear_panel_vertices_xy,
    )
    return MachinePoseFrame(
        placement=pose,
        bend_id=str(bend_id),
        phase=name,
        signed_angle_deg=signed_angle_deg,
        support_plane_zm=z,
        reverse_axis=reverse_axis,
        desired_midpoint_xm=x,
        rear_frame_applied=rear_panel_vertices_xy is not None,
        align_bisector=bisector,
    )


def compute_machine_pose(
    fold_state,
    bend_id: str,
    *,
    phase: str,
    support_plane_zm: float,
    reverse_axis: bool = False,
    rear_panel_vertices_xy=None,
    desired_midpoint_xm: float = 0.0,
) -> PlacementTransform3D:
    """Fast path used by all runtimes (including non-Qt search workers)."""
    return compute_machine_pose_frame(
        fold_state, bend_id, phase=phase,
        support_plane_zm=support_plane_zm,
        reverse_axis=reverse_axis,
        rear_panel_vertices_xy=rear_panel_vertices_xy,
        desired_midpoint_xm=desired_midpoint_xm,
    ).placement

def bend_support_plane_zm(
    outer_radius_mm: float,
    stroke_mm: float,
    *,
    retract_lift_mm: float = 0.0,
) -> float:
    """Common support height from actual V-bend penetration (machine Z).

    FAST, Stage B and playback may compute stroke from different tool
    evidence. For matching bend geometry and stroke, they MUST obtain the
    same sheet height. A positive retract lift applies only to the optional
    assisted handling preview, not the press forming phase.
    """
    outer = float(outer_radius_mm)
    stroke = float(stroke_mm)
    lift = float(retract_lift_mm)
    if (not all(isfinite(x) for x in (outer, stroke, lift))
            or outer < 0.0 or stroke < 0.0 or lift < 0.0):
        raise ValueError("invalid_bend_support_height")
    return outer - stroke + lift

def operation_start_stroke(state, bend_id, initial_angle, tooling):
    """Absolute penetration of the existing bend with this pass's die."""
    if abs(initial_angle) <= 1e-8:
        return 0.
    from .coupled_kinematics_2d import CoupledAirBendingKinematics
    model = CoupledAirBendingKinematics.from_tooling_and_fold_state(tooling, state, bend_id)
    return model.stroke_for_angle(abs(initial_angle))
