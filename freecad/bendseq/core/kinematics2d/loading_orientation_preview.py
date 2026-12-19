"""Operator-facing orientation for *unverified* manual/canonical playback.

This is a deterministic ergonomic display preference, not a collision,
fixture, rear-face contact or machine-access certification. Search-selected
orientation must always supersede this preview-only fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import dist, isfinite
from typing import Mapping, Sequence


@dataclass(frozen=True)
class LoadingOrientationPreview:
    bend_id: str
    reverse_axis: bool
    operator_reach_mm: float | None
    rear_reach_mm: float | None
    status: str

    def to_dict(self) -> dict:
        return {
            "bend_id": self.bend_id,
            "reverse_axis": self.reverse_axis,
            "operator_reach_mm": self.operator_reach_mm,
            "rear_reach_mm": self.rear_reach_mm,
            "status": self.status,
        }


def plan_preview_loading_orientations(
    state, panel_vertices_xy: Mapping[str, Sequence[tuple[float, float]]],
    order: Sequence[str], *, deadband_mm: float = 10.0,
    stations_xm_mm=(), centered_finger_count=0, spacing_mm=0.0, panel_meshes=None, operations=(),
) -> tuple[LoadingOrientationPreview, ...]:
    """Plan 180° machine-Z rotations along the supplied bending sequence.

    Computes each placement with previously completed bends *in an isolated
    FoldState*. The orientation maximising the operator-side projection
    places the shorter projected side toward the rear gauge. A deadband can
    suppress a gratuitous flip for nearly equal sides. No collision or
    rear-stop contact is checked.

    The result should NEVER be interpreted as an approved setup. Only an
    explicit selected search candidate can supply checked 2D/CAD evidence.
    """
    from .gauge_preview import centered_gauge_stations, gauge_rear_envelope_from_faces
    from .panel_kinematics import FoldState
    from .preview_mesh_3d import build_sheet_preview_faces
    from .machine_pose_contract import compute_machine_pose

    if not isfinite(deadband_mm) or deadband_mm < 0:
        raise ValueError("nonnegative finite deadband required")
    if len(order) != len(set(order)):
        raise ValueError("duplicate bends in playback order")
    if any(b not in state.bends for b in order):
        raise ValueError("unknown bend in playback order")

    isolated = FoldState(state.graph, state.fixed_panel)
    complete_vertices = all(
        len(panel_vertices_xy.get(panel_id, ())) >= 3
        for panel_id in isolated.transforms
    )
    result: list[LoadingOrientationPreview] = []
    timeline = ((op.bend_id, op.target_angle_deg) for op in operations) if operations else (
        (bid, isolated.bends[bid].angle_deg) for bid in order)
    for bend_id, target in timeline:
        if not complete_vertices:
            result.append(LoadingOrientationPreview(
                bend_id, False, None, None, "UNVERIFIED_POSE_UNAVAILABLE",
            ))
            isolated.set_angle(bend_id, float(target))
            continue
        zone = isolated.bends[bend_id].bend_zone
        z = float(zone.outer_radius_mm) if zone is not None else 0.0
        setups = []
        for reverse in (False, True):
            try:
                # Match the actual 2D/3D playback pose. The operation-cost
                # helper auto-orients the fixed panel toward the rear when
                # passed vertices; that extra rotation changes the meaning
                # of reverse_axis and can put the LONG side at +s/right.
                placement = compute_machine_pose(
                    isolated, bend_id, support_plane_zm=z,
                    phase="APPROACH",
                    reverse_axis=reverse,
                )
            except (ValueError, TypeError, KeyError, AttributeError):
                # An unavailable pose is NOT evidence that this orientation
                # is physically obstructed. Keep the decision unverified.
                continue
            projected = [
                -placement.apply(isolated.transforms[panel_id].point(
                    (float(x), float(y), 0.0)
                ))[1]
                for panel_id, vertices in panel_vertices_xy.items()
                if panel_id in isolated.transforms
                for x, y in vertices
            ]
            if projected and all(isfinite(s) for s in projected):
                contacts = ()
                if (stations_xm_mm or centered_finger_count) and zone is not None:
                    faces = build_sheet_preview_faces(
                        isolated, panel_vertices_xy, bend_id, None,
                        machine_placement=placement, panel_meshes=panel_meshes,
                    )
                    half = dist(*isolated.bends[bend_id].axis_xyz)/2
                    stations = (centered_gauge_stations(faces, centered_finger_count, spacing_mm,
                                                       window=(-half, half), min_depth=zone.half_width_mm)
                                if centered_finger_count else stations_xm_mm)
                    contacts = tuple(
                        edge[0] for station in stations
                        if (edge := gauge_rear_envelope_from_faces(faces, station)) is not None
                    )
                setups.append((reverse, max(0.0, -min(projected)),
                               max(0.0, max(projected)), contacts))
        if not setups:
            result.append(LoadingOrientationPreview(
                bend_id, False, None, None, "UNVERIFIED_POSE_UNAVAILABLE",
            ))
        else:
            normal = next((v for v in setups if not v[0]), None)
            # Prefer the largest difference (operator projection minus rear).
            # When both orientations are effectively equivalent, retain the
            # normal orientation to avoid gratuitous flip animations.
            if any(v[3] for v in setups):
                best = min(setups, key=lambda v: (-len(v[3]), max(v[3], default=0), v[0]))
            else:
                best = max(setups, key=lambda v: (v[1] - v[2], not v[0]))
                if (normal is not None and best[0]
                        and (best[1] - best[2]) - (normal[1] - normal[2])
                        <= deadband_mm):
                    best = normal
            rear = max(best[3], default=best[2])
            result.append(LoadingOrientationPreview(
                bend_id, best[0], best[1], rear,
                ("ERGONOMIC_ONLY_NOT_CAD_VALIDATED"
                 if best[3] or rear <= best[1] + 1e-4 else
                 "UNVERIFIED_SHORT_REAR_POSE_UNAVAILABLE"),
            ))
        isolated.set_angle(bend_id, float(target))
    return tuple(result)
