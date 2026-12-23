"""Operator dimensions use the planned before/after timeline, not live playback."""
from dataclasses import dataclass
from math import dist

from ..core.kinematics2d.flange_geometry import outside_dimension
from ..core.kinematics2d.machine_pose_contract import (
    bend_support_plane_zm, compute_machine_pose, operation_start_stroke,
)
from ..core.kinematics2d.panel_kinematics import FoldState
from ..core.kinematics2d.preview_mesh_3d import build_sheet_preview_faces
from ..core.kinematics2d.staged_orientation import reverse_axis_for_operation
from .localization import interface_language, tr
from .pdf_backgauge import PdfGauge, gauge_for_pdf


_GAUGE_ERRORS = (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError, ImportError)


def approach_placement(state, bid, tooling, reverse, rear_frame, station, *, solver=compute_machine_pose):
    """The same actual start pose is used in the operator table and PDF."""
    stroke = operation_start_stroke(state, bid, state.angles[bid], tooling)
    outer_radius = state.bends[bid].bend_zone.outer_radius_mm
    return solver(state, bid, phase="APPROACH",
                  support_plane_zm=bend_support_plane_zm(outer_radius, stroke),
                  reverse_axis=reverse, rear_panel_vertices_xy=rear_frame,
                  desired_midpoint_xm=station)


def post_operation_dimension(session, state, operation):
    """L uses the cumulative target of this operation, including prior folds."""
    bid = operation.bend_id
    flange = getattr(session, "local_flanges", {}).get(bid)
    return outside_dimension(state, bid, flange, panels=session.panel_vertices_xy)


@dataclass(frozen=True)
class OperatorDimensions:
    gauge: PdfGauge
    outside_mm: float | None = None

    def gauge_note(self):
        warning = tr("pdf_contact_unconfirmed") if self.gauge.stop is not None and self.gauge.nominal else ""
        notes = (*self.gauge.note.split(" · "), warning)
        return " · ".join(dict.fromkeys(filter(None, notes)))


def _setup_key(setup):
    """Only geometry-affecting inputs, not changing playback ram position."""
    return (id(getattr(setup, "punch", None)), id(getattr(setup, "die", None)),
            getattr(setup, "aligned", False), getattr(setup, "sheet_bottom_z_mm", 0.),
            getattr(setup, "station_xm_mm", 0.), getattr(setup, "die_length_override_mm", None),
            getattr(setup, "length_override_mm", None), getattr(setup, "die_section_spans_xm", ()),
            getattr(setup, "die_section_offsets_xm", ()), id(getattr(setup, "station_layout", None)))


def planned_dimensions(workspace, orientations, tools):
    """Return small numeric rows, with no retained faces or native objects.

    Reuse across animation ticks; re-evaluate after a plan, tool, gauge,
    station, orientation, or machine geometry change. Cached CAD bounds
    are checked separately from the configuration (native models can change).
    """
    session = workspace.session
    steps = tuple(session.controller.operation_steps)
    model = workspace.backgauge_model
    machine = getattr(getattr(workspace, "_preview_3d", None), "_machine", None)
    width = getattr(machine, "ram_mount_width", 0.)
    setups = tuple(tools.get(op.operation_id, workspace.tooling_setup) for op in steps)
    limits = []
    if model is not None and model.cad_geometry_enabled:
        for index, setup in enumerate(setups):
            try:
                limits.append(workspace._gauge_limit_geometry(index, setup))
            except _GAUGE_ERRORS as exc:
                limits.append((type(exc).__name__, str(exc)))
    # Use only identity for immutable session geometry, values for workspace
    # settings. Store no live FoldState: that would change on every tick.
    key = (id(session), id(session.graph), session.fixed_panel, id(session.panel_vertices_xy),
           tuple(sorted(getattr(session, "local_flanges", {}).items())), steps, tuple(sorted(orientations.items())),
           frozenset(getattr(workspace, "_fast_advisory_orientation_keys", ())), width,
           model.to_dict() if model is not None else None, tuple(_setup_key(s) for s in setups),
           tuple(limits), interface_language(),
           repr(getattr(workspace, "_program_meta", {}).get("axes", {})))
    cached = getattr(workspace, "_operator_dimensions_cache", None)
    if cached and cached[0] == key:
        return cached[1]
    state = FoldState(session.graph, session.fixed_panel)
    meshes = getattr(getattr(session, "unfold_data", None), "panel_meshes", None)
    rows = {}
    for index, (op, setup) in enumerate(zip(steps, setups)):
        bid = op.bend_id
        reverse = reverse_axis_for_operation(orientations, bid, op.operation_id)
        rear_frame = workspace._rear_frame_for_preview(index)
        station = getattr(setup, "station_xm_mm", 0.)
        try:
            placement = approach_placement(state, bid, setup, reverse, rear_frame, station)
            before = build_sheet_preview_faces(state, session.panel_vertices_xy, bid, None,
                                                machine_placement=placement, panel_meshes=meshes)
            gauge = gauge_for_pdf(workspace, index, op, before, station,
                                  bend_length=dist(*state.bends[bid].axis_xyz), ram_width=width)
        except _GAUGE_ERRORS as exc:
            gauge = PdfGauge(note=tr("gauge_limit_geometry_unavailable", error=str(exc)))
        state.set_angle(bid, op.target_angle_deg)
        outside, _ = post_operation_dimension(session, state, op)
        rows[op.operation_id] = OperatorDimensions(gauge, outside)
    workspace._operator_dimensions_cache = key, rows
    return rows
