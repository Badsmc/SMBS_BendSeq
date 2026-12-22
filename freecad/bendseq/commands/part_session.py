"""Selection validation, SheetMetal extraction and active part state."""
from __future__ import annotations

import re
import traceback
from dataclasses import (
    dataclass,
    field,
    replace,
)
from freecad.bendseq.ui.localization import (
    tr,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import (
    BendSequenceController,
    PlaybackStatus,
)
from freecad.bendseq.core.kinematics2d.staged_bends import (
    StagedBendSequenceController,
)
from freecad.bendseq.core.kinematics2d.panel_graph import (
    PanelGraph,
    graph_from_panel_build,
)
from freecad.bendseq.core.kinematics2d.panel_kinematics import (
    FoldState,
    KinematicsError,
)
from .workspace_runtime import (
    _log,
    _error,
)


class SelectionWarning(RuntimeError):
    """Expected user-selection or document precondition warning (no traceback)."""


def validate_selection_preconditions(doc, selection) -> list:
    """Validate that an active FreeCAD document and a non-empty selection exist.

    Raises SelectionWarning if preconditions are not met before any geometry
    pipeline, unfold reading, or scene update is invoked.
    """
    sel_list = list(selection) if selection else []
    if doc is None and sel_list:
        doc = getattr(sel_list[0], "Document", None)
    if doc is None:
        raise SelectionWarning(
            tr("no_freecad_document_is_open_open_a_sheet_metal")
        )
    if not sel_list:
        raise SelectionWarning(
            tr("no_part_selected_select_a_sheet_metal_body_bend")
        )
    return sel_list


def execute_load_part(
    current_session: LoadedPartSession | None,
    doc,
    selection,
    build_fn=None,
) -> tuple[str, LoadedPartSession | None, str]:
    """Execute part loading with early precondition checks and session preservation.

    Returns (outcome, session_after, message) where outcome is one of:
      - "warning": expected precondition issue (no doc / empty selection);
        current_session is preserved untouched and build_fn is NOT called.
      - "loaded": new LoadedPartSession built and returned.
      - "error": unexpected error during build; current_session is preserved.
    """
    try:
        sel_list = validate_selection_preconditions(doc, selection)
    except SelectionWarning as warn_exc:
        return "warning", current_session, str(warn_exc)

    if doc is None and sel_list:
        doc = getattr(sel_list[0], "Document", None)

    _log("load_part: enter")
    builder = build_part_session if build_fn is None else build_fn
    try:
        new_session = builder(doc, sel_list)
    except SelectionWarning as warn_exc:
        msg = str(warn_exc)
        _log("load_part: exit (selection warning, session preserved)")
        return "warning", current_session, msg
    except Exception as exc:
        msg = tr("could_not_load_the_part", error=exc)
        _error(msg + "\n" + traceback.format_exc())
        _log("load_part: exit (error, session preserved)")
        return "error", current_session, msg

    b = new_session.active_bend
    z = b.bend_zone
    msg = (
        tr("part_loaded_panels_bends_t_mm_inner_r_mm").format(
            new_session.part_label,
            len(new_session.graph.panels),
            len(new_session.ordered_bends),
            z.thickness_mm,
            z.inner_radius_mm,
            z.k_factor_ansi,
            z.bend_allowance_mm,
        )
    )
    _log(
        "Loaded part '{}': {} panels, {} bends; active={} target={:+.1f} deg".format(
            new_session.part_label,
            len(new_session.graph.panels),
            len(new_session.ordered_bends),
            b.bend_id,
            b.angle_deg,
        )
    )
    _log("load_part: exit (loaded)")
    return "loaded", new_session, msg


@dataclass
class LoadedPartSession:
    """Active 2.5D session bound to a real SheetMetal part and FoldState."""
    part_label: str
    unfold_data: object
    panel_build: object
    graph: PanelGraph
    panel_vertices_xy: dict
    fixed_panel: str
    fold_state: FoldState
    active_bend_index: int = 0
    local_bend_dimensions_mm: dict = field(default_factory=dict)
    local_flanges: dict = field(default_factory=dict, init=False)
    controller: BendSequenceController = field(init=False)

    def __post_init__(self) -> None:
        from ..core.kinematics2d.flange_geometry import local_flange
        self.controller = StagedBendSequenceController(self.fold_state)
        contours = dict(self.panel_vertices_xy)
        # Ordered vertices alone reduce a curved edge to a straight chord.
        for panel, face in zip(getattr(self.panel_build, "panels", ()),
                               getattr(self.panel_build, "panel_faces", ())):
            wire = face.OuterWire
            if any(type(edge.Curve).__name__ not in ("Line", "LineSegment")
                   for edge in getattr(wire, "Edges", ())):
                try:
                    contours[panel.panel_id] = tuple((v.x, v.y) for v in wire.discretize(Deflection=.05))
                except (RuntimeError, ValueError, AttributeError):
                    contours.pop(panel.panel_id, None)
        for bid in self.fold_state.bends:
            flange = local_flange(self.fold_state, contours, bid,
                                  outline=getattr(self.panel_build, "outline_vertices_xy", ()))
            self.local_flanges[bid] = flange
            if flange is not None and not flange.variable:
                self.local_bend_dimensions_mm[bid] = flange.pitch
            else:
                self.local_bend_dimensions_mm.pop(bid, None)
        if self.active_bend_index != 0:
            self.controller.select_operation(self.active_bend_index)

    @property
    def ordered_bends(self):
        # Operations may visit one physical bend twice, but FoldState uses
        # the original physical bend ID for both geometric stages.
        return tuple(
            replace(self.controller.bend_for(op.bend_id), angle_deg=op.target_angle_deg)
            for op in self.controller.operation_steps
        )

    @property
    def bend_order(self) -> tuple[str, ...]:
        return self.controller.order

    @property
    def canonical_order(self) -> tuple[str, ...]:
        return self.controller.canonical_order

    def can_reorder(self) -> bool:
        return self.controller.can_reorder()

    def set_bend_order(self, order) -> None:
        self.controller.set_bend_order(order)
        self.active_bend_index = self.controller.active_index

    def move_up(self, index: int | None = None) -> int:
        new_idx = self.controller.move_up(index)
        self.active_bend_index = self.controller.active_index
        return new_idx

    def move_down(self, index: int | None = None) -> int:
        new_idx = self.controller.move_down(index)
        self.active_bend_index = self.controller.active_index
        return new_idx

    def restore_canonical_order(self) -> None:
        self.controller.restore_canonical_order()
        self.active_bend_index = self.controller.active_index

    @property
    def active_bend(self):
        return self.controller.active_bend

    @property
    def active_bend_id(self) -> str:
        return self.controller.active_bend_id

    @property
    def target_angle_deg(self) -> float:
        return self.controller.target_angle_deg

    @property
    def current_angle_deg(self) -> float:
        return self.controller.current_angle_deg

    @property
    def playback_status(self) -> PlaybackStatus:
        return self.controller.status

    def select_bend_index(self, index: int) -> None:
        if not 0 <= index < len(self.ordered_bends):
            raise KinematicsError("Bend index out of range: {}".format(index))
        self.controller.select_operation(int(index))
        self.active_bend_index = self.controller.active_index

    def set_active_angle(self, signed_angle_deg: float) -> None:
        """Atomically update active bend angle via controller & FoldState."""
        self.controller.set_manual_angle(float(signed_angle_deg))
        self.active_bend_index = self.controller.active_index

    def fold_all_to_target(self) -> None:
        """Set all bends in the rooted kinematic tree to their target fold angles."""
        for rb in self.ordered_bends:
            self.fold_state.set_angle(rb.bend_id, rb.angle_deg)
        self.controller._sync_status_when_stopped()
        self.active_bend_index = self.controller.active_index

    def reset_active_bend(self) -> None:
        """Reset the active bend to 0 deg."""
        self.controller.set_manual_angle(0.0)
        self.active_bend_index = self.controller.active_index

    def reset_all_bends(self) -> None:
        """Reset all bends to 0 deg (flat pattern) and return controller to IDLE."""
        self.controller.reset()
        self.active_bend_index = self.controller.active_index

    def play_all(self) -> None:
        self.controller.play_all()
        self.active_bend_index = self.controller.active_index

    def pause(self) -> None:
        self.controller.pause()
        self.active_bend_index = self.controller.active_index

    def resume(self) -> None:
        self.controller.resume()
        self.active_bend_index = self.controller.active_index

    def advance_time(self, dt_sec: float) -> bool:
        changed = self.controller.advance_time(dt_sec)
        self.active_bend_index = self.controller.active_index
        return changed

    def next_step(self) -> None:
        self.controller.next_step()
        self.active_bend_index = self.controller.active_index

    def previous_step(self) -> None:
        self.controller.previous_step()
        self.active_bend_index = self.controller.active_index

    def status_line(self) -> str:
        return self.controller.status_line()

    def cross_section(self, segments: int = 24) -> dict:
        return self.fold_state.cross_section_2d(
            self.active_bend_id, self.panel_vertices_xy, segments=segments
        )


def is_sheetmetal_unfold(obj):
    """FreeCAD appends digits when the original internal name is taken."""
    if getattr(obj, "BendSeqFlat", ""):
        return True
    return (hasattr(obj, "baseObject")
            and re.search(r"_Unfold[0-9]*$", getattr(obj, "Name", "")) is not None)


def resolve_selected_unfold(doc, selection) -> str:
    """Resolve the SheetMetal unfold object name for the user's FreeCAD selection.

    Fails closed with a clear diagnostic message if no document is open, no
    object is selected, or no matching SheetMetal unfold object exists.
    Never modifies the FreeCAD document.
    """
    sel_list = validate_selection_preconditions(doc, selection)

    unfolds = [
        o for o in getattr(doc, "Objects", ())
        if is_sheetmetal_unfold(o)
    ]
    if not unfolds:
        raise SelectionWarning(
            tr("no_sheetmetal_unfold_object_unfold_was_found_create_an")
        )

    selected = sel_list[0]
    sel_name = getattr(selected, "Name", "")

    # 1. Direct selection of the unfold object itself
    for u in unfolds:
        if u.Name == sel_name:
            return u.Name

    owners = [u.Name for u in unfolds
              if any(getattr(link, "Name", link) == sel_name
                     for link in (u.Group if getattr(u, "BendSeqFlat", "") else getattr(u, "UnfoldSketches", ()) or ()))]
    if len(owners) == 1:
        return owners[0]

    # 2. Selection of the source object, parent Body, or associated unfold sketch
    matching = []
    for u in unfolds:
        try:
            linked, subs = u.baseObject
        except (AttributeError, TypeError, ValueError):
            continue
        linked_name = getattr(linked, "Name", "")
        sub_prefix = str(subs[0]).split(".", 1)[0] if subs else ""
        body_group = {getattr(g, "Name", "") for g in getattr(selected, "Group", ())}
        if (
            sel_name in (linked_name, sub_prefix)
            or linked_name in body_group
            or sub_prefix in body_group
            or re.fullmatch(re.escape(u.Name) + r"_Sketch(?:_Bends|_Labels)?[0-9]*", sel_name)
        ):
            matching.append(u.Name)

    if len(matching) == 1:
        return matching[0]
    if (len(unfolds) == 1 and hasattr(selected, "Shape")
            and "_Unfold" not in sel_name):
        return unfolds[0].Name
    raise SelectionWarning(
        tr("could_not_unambiguously_match_to_a_sheetmetal_unfold").format(
            getattr(selected, "Label", sel_name)
        )
    )


def build_part_session(doc, selection, fixed_panel: str | None = None) -> LoadedPartSession:
    """Build a LoadedPartSession from the active FreeCAD document and selection."""
    from freecad.bendseq.integration.panel_builder import build_panels
    from freecad.bendseq.integration.sheetmetal_unfold_reader import read_unfold

    unfold_name = resolve_selected_unfold(doc, selection)
    obj = doc.getObject(unfold_name)
    if getattr(obj, "BendSeqFlat", ""):
        from ..integration.manual_project import reopen
        return reopen(obj)
    unfold_data = read_unfold(unfold_name, doc)
    panel_build = build_panels(unfold_name=unfold_name, document=doc, unfold_data=unfold_data)
    graph = graph_from_panel_build(panel_build)

    panel_vertices_xy = {}
    for panel, face in zip(panel_build.panels, panel_build.panel_faces):
        verts = getattr(face.OuterWire, "OrderedVertexes", None) or face.Vertexes
        panel_vertices_xy[panel.panel_id] = tuple(
            (float(v.Point.x), float(v.Point.y)) for v in verts
        )

    if fixed_panel is None or fixed_panel not in graph.panels:
        rc = getattr(unfold_data, "root_centroid_xy", None)
        if rc is not None and panel_build.panels:
            from math import hypot
            fixed_panel = min(
                panel_build.panels,
                key=lambda p: hypot(p.centroid_xy[0] - rc[0], p.centroid_xy[1] - rc[1]),
            ).panel_id
        else:
            fixed_panel = panel_build.connections[0].panel_a

    fold_state = FoldState(graph, fixed_panel)
    # Local bend-line distance is independent of the visual machine setup.
    sel_label = getattr(selection[0], "Label", getattr(selection[0], "Name", unfold_name))
    return LoadedPartSession(
        part_label=str(sel_label),
        unfold_data=unfold_data,
        panel_build=panel_build,
        graph=graph,
        panel_vertices_xy=panel_vertices_xy,
        fixed_panel=fixed_panel,
        fold_state=fold_state,
        active_bend_index=0,
    )
