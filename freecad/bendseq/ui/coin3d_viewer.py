"""GPU-backed SMBS preview using FreeCAD's Coin3D/Quarter scenegraph.

This viewer is visualization only. It never alters FoldState, FreeCAD Shapes or
native OCC collision geometry. Mesh topology is retained across frames; only
SoCoordinate3 point arrays change for bending panels. Tools are rebuilt only
when the tool configuration changes; punch stroke uses SoTranslation.
"""
from __future__ import annotations

from dataclasses import dataclass
from .operator_view import EYE, orientation
from .visual_palette import read_palette, sheet_role, segment_role, set_material, rgb

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.ui.tool_segment_display import (
    profile_faces, marked_sections, section_boundary_edges,
)


def _sheet_matrix(coin, placement):
    """Express the machine placement in preview axes (-Y, X, Z).

    Coin uses row vectors. Map the origin and three preview basis vectors
    through the same placement as the collision viewer.
    """
    from math import isfinite

    def project(point):
        x, y, z = placement.apply(point)
        return (-float(y), float(x), float(z))

    origin = project((0., 0., 0.))
    rows = []
    for axis in ((0., -1., 0.), (1., 0., 0.), (0., 0., 1.)):
        rows.extend(a - b for a, b in zip(project(axis), origin))
        rows.append(0.)
    rows.extend((*origin, 1.))
    if not all(map(isfinite, rows)):
        raise ValueError("Nonfinite sheet placement")
    return coin.SbMatrix(*rows)


def _document_is_open(app, name):
    """Check FreeCAD documents without getDocument's missing-name exception.

    FreeCAD 1.1 macOS raises on App.getDocument("nonexistent") rather
    than returning None. listDocuments() is a mapping of *open* documents
    and can be checked without triggering that exception.
    """
    return bool(name) and str(name) in app.listDocuments()

# Lazily imported from the UI constructor: headless imports remain supported.
_SHEET_EDGE_KINDS = frozenset(("panel_edge", "zone_end"))


@dataclass
class _FaceNode:
    root: object
    coordinates: object
    topology: object
    material: object
    kind: str
    vertex_count: int


def _face_node(coin, face):
    if len(face.vertices) < 3:
        return None
    # A cap is often a nonconvex punch/die cross-section. Coin's SoFaceSet
    # may fill across the concavity (the dark end blocks reported on macOS).
    # Use deterministic ear-clipping triangles derived from the REAL profile.
    # Profiles with holes are not sealed: never falsely cover the openings.
    if face.holes:
        return None
    triangles = None
    if face.kind in ("punch_cap", "die_cap"):
        from freecad.bendseq.ui.tool_cap_triangulation import (
            CapTriangulationError, triangulate_tool_cap,
        )
        try:
            triangles = triangulate_tool_cap(face.vertices)
        except CapTriangulationError:
            # Refuse an inaccurate filled surface. The actual sidewalls
            # and the OCC tooling stay unaffected and still display.
            return None

    node = coin.SoSeparator()
    material = coin.SoMaterial()
    coordinates = coin.SoCoordinate3()
    coordinates.point.setValues(0, len(face.vertices), list(face.vertices))
    if triangles is not None:
        facets = coin.SoIndexedFaceSet()
        indices = []
        for triangle in triangles:
            indices.extend(triangle)
            indices.append(-1)
        facets.coordIndex.setValues(0, len(indices), indices)
    else:
        facets = coin.SoLineSet() if face.kind.endswith("_seam") else coin.SoFaceSet()
        facets.numVertices.setValues(0, 1, [len(face.vertices)])
    binding = coin.SoMaterialBinding()
    binding.value = coin.SoMaterialBinding.OVERALL
    node.addChild(binding)
    material.setOverride(True)
    node.addChild(material)
    node.addChild(coordinates)
    node.addChild(facets)
    return _FaceNode(node, coordinates, facets, material, face.kind,
                     len(face.vertices))


def create_coin_viewer(parent=None):
    """Use Python Quarter when available, otherwise native FreeCAD Coin view.

    FreeCAD ships Quarter in C++ on some macOS builds without exporting
    pivy.quarter to Python. That is not a missing Coin3D renderer.
    """
    try:
        from pivy import coin
    except (ImportError, OSError) as exc:
        # Keep the rest of the workbench operational. There is no software
        # 3D fallback, only an explicit unavailable 3D surface.
        from freecad.bendseq.commands.pressbrake_2d import _qt
        _, _, QtWidgets = _qt()
        reason = str(exc)

        class UnavailableCoinViewer(QtWidgets.QWidget):
            _native = False
            _available = False

            def __init__(self, parent=None):
                super().__init__(parent)
                self.setObjectName("SMBS_Coin3D_Unavailable")
                layout = QtWidgets.QVBoxLayout(self)
                note = QtWidgets.QLabel(
                    tr("3d_coin3d_is_unavailable_pivy_coin_could_not_be", reason=reason)
                )
                note.setWordWrap(True)
                layout.addWidget(note)

            def release(self):
                pass

            def clear_preview(self):
                pass

            def attach_document(self, _name):
                raise RuntimeError(
                    tr("coin3d_is_unavailable_in_freecad_python", reason=reason)
                )

            def reset_camera(self, *, whole_scene=False):
                pass

        return UnavailableCoinViewer(parent)
    # FreeCAD embeds Coin3D in its own GUI/selection event loop. Avoid
    # installing a second Python Quarter event handler inside FreeCAD: it can
    # leave stale callbacks and crash in GUIApplication::notify / Selection.
    # Keep QuarterWidget for standalone Pivy use outside the FreeCAD GUI.
    try:
        import FreeCADGui as _FreeCADGui  # noqa: F401
        _inside_freecad_gui = True
    except ImportError:
        _inside_freecad_gui = False

    QuarterWidget = None
    if not _inside_freecad_gui:
        try:
            from pivy.quarter import QuarterWidget
        except (ImportError, OSError):
            QuarterWidget = None
    from freecad.bendseq.commands.pressbrake_2d import _qt
    QtCore, _, QtWidgets = _qt()
    if QuarterWidget is None:
        base = QtWidgets.QWidget
    else:
        base = QuarterWidget

    class CoinPreviewWidget(base):
        def __init__(self, parent=None):
            super().__init__(parent=parent)
            self._native = QuarterWidget is None
            self._available = True
            self._native_view = None
            self._native_root = None
            self._native_doc = None
            self._native_source_doc = None
            self._native_notice = None
            if self._native:
                layout = QtWidgets.QVBoxLayout(self)
                self._native_notice = QtWidgets.QLabel(
                    tr("coin3d_uses_freecad_s_3d_view_rotate_and_zoom")
                )
                self._native_notice.setWordWrap(True)
                layout.addWidget(self._native_notice)
                layout.addStretch(1)
            self.setObjectName("SMBS_Coin3D_Viewer")
            self.setMinimumHeight(240)
            self._coin = coin
            self._root = coin.SoSeparator()
            # An explicit camera is owned by this scene, not by the FCStd
            # document or a second FreeCAD 3D view.
            self._camera = None
            if not self._native:
                self._camera = coin.SoPerspectiveCamera()
                self._camera.orientation.setValue(orientation(coin))
                self._root.addChild(self._camera)
            self._sheet_root = coin.SoSeparator()
            self._tool_root = coin.SoSeparator()
            self._collision_root = coin.SoSeparator()
            from freecad.bendseq.ui.coin3d_machine import CoinMachineScene
            self._machine = CoinMachineScene(coin)
            self._collision_count = 0
            self._section = coin.SoClipPlane()
            self._section.on.setValue(False)
            self._root.addChild(self._section)
            self._normal = coin.SoSwitch()
            self._normal.whichChild.setValue(coin.SO_SWITCH_ALL)
            self._root.addChild(self._normal)
            self._review = coin.SoSeparator()
            self._root.addChild(self._review)
            self._ghost = coin.SoSeparator()
            self._normal.addChild(self._ghost)
            self._normal.addChild(self._machine.root)
            sheet = coin.SoSeparator()
            self._sheet_motion = coin.SoMatrixTransform()
            sheet.addChild(self._sheet_motion)
            sheet.addChild(self._sheet_root)
            self._normal.addChild(sheet)
            self._normal.addChild(self._tool_root)
            self._normal.addChild(self._collision_root)
            if not self._native:
                self.setSceneGraph(self._root)
            self._sheet_batches = {}
            self._sheet_edge_materials = []
            self._palette = read_palette()
            self._sheet_edge_rgb = rgb(self._palette["SheetEdgeColor"])
            self._sheet_materials = []
            self._tool_materials = []
            self._collision_materials = []
            self._tool_key = None
            self._tool_base_ram_z = 0.0
            self._punch_motion = None
            self._collision_count = 0
            self._initial_fit_done = False
            self._last_sheet_face_count = 0
            self._sheet_topology = None
            self._last_faces = ()
            self._sheet_style = None
            self._sheet_placement = None
            # Camera-only movement is local to this temporary viewer.
            # Polling avoids global event filters and native Coin callbacks.
            import weakref
            self._detail_refresh_ref = None
            self._weak_method = weakref.WeakMethod
            self._camera_sample = None
            self._camera_moving = False
            self._camera_quiet_ticks = 0
            self._camera_timer = QtCore.QTimer(self)
            self._camera_timer.setInterval(80)
            self._camera_timer.timeout.connect(self._poll_camera_motion)

        def set_detail_refresh(self, callback):
            self._detail_refresh_ref = self._weak_method(callback)

        def camera_motion_active(self):
            return self._camera_moving

        def _camera_signature(self):
            if self._native:
                import FreeCAD as App
                if not (self._native_doc and _document_is_open(App, self._native_doc)
                        and _document_is_open(App, self._native_source_doc)):
                    return None
                if self._native_view is None:
                    return None
                camera = self._native_view.getCameraNode()
            else:
                camera = self._camera
            if camera is None:
                return None
            position = camera.position.getValue().getValue()
            rotation = camera.orientation.getValue().getValue()
            scale = getattr(camera, "height", None)
            if scale is None:
                scale = getattr(camera, "heightAngle", None)
            return tuple(round(float(x), 6) for x in (*position, *rotation,
                         camera.focalDistance.getValue(),
                         scale.getValue() if scale is not None else 0.0))

        def _stop_camera_motion(self):
            self._camera_timer.stop()
            self._camera_sample = None
            self._camera_moving = False
            self._camera_quiet_ticks = 0

        def _safe_camera_signature(self):
            try:
                return self._camera_signature()
            except (RuntimeError, ReferenceError, AttributeError, TypeError):
                return None

        def _poll_camera_motion(self):
            # A native animation tab may be closed independently of the
            # workspace. Never dereference a destroyed native view.
            signature = self._safe_camera_signature()
            if signature is None:
                self._stop_camera_motion()
                return
            previous = self._camera_moving
            if self._camera_sample is not None and signature != self._camera_sample:
                self._camera_moving = True
                self._camera_quiet_ticks = 0
            elif self._camera_moving:
                self._camera_quiet_ticks += 1
                if self._camera_quiet_ticks >= 3:
                    self._camera_moving = False
            self._camera_sample = signature
            if previous != self._camera_moving and self._detail_refresh_ref:
                refresh = self._detail_refresh_ref()
                if refresh is not None:
                    refresh()

        def attach_document(self, name):
            """Create a dedicated temporary FreeCAD 3D document for animation.

            Do not insert Coin nodes into the source FCStd scenegraph. Each
            simulation owns its separate native Inventor view and its single
            ephemeral SoSeparator. This does not add model objects or save
            anything to the source or temporary document.
            """
            if not self._native:
                return
            import FreeCAD as App
            import FreeCADGui as Gui
            source_name = str(name or "")
            if not _document_is_open(App, source_name):
                raise RuntimeError(tr("the_source_fcstd_document_is_closed"))
            if self._native_doc is not None:
                existing = _document_is_open(App, self._native_doc)
                if (self._native_source_doc == source_name
                        and existing
                        and self._native_root is not None):
                    return
                self.detach_document()

            # A normal, empty document creates its own FreeCAD Coin3D MDI
            # window; hidden documents cannot supply an interactive view.
            # Reserve the prefix and avoid overriding any user's document.
            number = 1
            while _document_is_open(App, "SMBS_Animation_{:02d}".format(number)):
                number += 1
            temporary_name = "SMBS_Animation_{:02d}".format(number)
            created = None
            root = None
            try:
                created = App.newDocument(temporary_name)
                temporary_name = str(created.Name)
                gui_doc = Gui.getDocument(temporary_name)
                if gui_doc is None:
                    raise RuntimeError(
                        tr("freecad_could_not_open_the_temporary_3d_document")
                    )
                view = gui_doc.activeView()
                if view is None or not hasattr(view, "getSceneGraph"):
                    raise RuntimeError(
                        tr("the_temporary_document_has_no_coin3d_view")
                    )
                root = view.getSceneGraph()
                if root is None:
                    raise RuntimeError(
                        tr("temporary_document_coin3d_graph_unavailable")
                    )
                root.addChild(self._root)
                self._native_root = root
                self._native_view = view
                self._native_doc = temporary_name
                self._native_source_doc = source_name
                self._initial_fit_done = False
                self._native_notice.setText(
                    tr("3d_animation_opened_in_a_separate_freecad_window_motion", document=temporary_name)
                )
            except Exception:
                if root is not None:
                    try:
                        root.removeChild(self._root)
                    except (RuntimeError, AttributeError, ValueError):
                        pass
                if created is not None:
                    try:
                        App.closeDocument(temporary_name)
                    except (RuntimeError, AttributeError):
                        pass
                raise
            finally:
                # FreeCAD makes newly created documents active. Restore the
                # actual source so subsequent commands and Ctrl+S target FCStd.
                try:
                    if _document_is_open(App, source_name):
                        App.setActiveDocument(source_name)
                except (RuntimeError, AttributeError):
                    pass

        def detach_document(self):
            self._stop_camera_motion()
            if not self._native:
                return
            import FreeCAD as App
            name = self._native_doc
            source_name = self._native_source_doc
            native_still_open = bool(name and _document_is_open(App, name))
            # Closing SMBS_Animation_XX from FreeCAD destroys its native
            # scenegraph. Never dereference the old Coin root afterwards:
            # keep the reusable SMBS scene and create a fresh document on
            # the next render instead.
            if self._native_root is not None and native_still_open:
                try:
                    self._native_root.removeChild(self._root)
                except (RuntimeError, AttributeError, ValueError):
                    pass
            self._native_root = None
            self._native_view = None
            self._native_doc = None
            self._native_source_doc = None
            try:
                # Only close a document that we created, never source.
                if name != source_name and native_still_open:
                    App.closeDocument(name)
            finally:
                if _document_is_open(App, source_name):
                    App.setActiveDocument(source_name)

        def show_view(self):
            if self._native and self._native_doc:
                import FreeCAD as App
                if _document_is_open(App, self._native_doc):
                    App.setActiveDocument(self._native_doc)

        def release(self):
            self.detach_document()

        def clear_preview(self):
            self._stop_camera_motion()
            self._ghost.removeAllChildren()
            self._review.removeAllChildren()
            self._section.on.setValue(False)
            self._normal.whichChild.setValue(self._coin.SO_SWITCH_ALL)
            self._sheet_root.removeAllChildren()
            self._tool_root.removeAllChildren()
            self._collision_root.removeAllChildren()
            self._collision_count = 0
            self._machine.clear()
            self._sheet_batches.clear()
            self._sheet_edge_materials.clear()
            self._sheet_materials.clear()
            self._tool_materials.clear()
            self._collision_materials.clear()
            self._sheet_topology = None
            self._tool_key = None
            self._punch_motion = None
            self._initial_fit_done = False
            self._last_faces = ()
            self._sheet_style = None
            self._sheet_motion.matrix.setValue(coin.SbMatrix.identity())
            self._sheet_placement = None

        def _bind_color(self, collection, material, role, shade=1., field="diffuseColor"):
            binding = (material, role, shade, field)
            set_material(material, self._palette, role, shade, field)
            collection.append(binding)

        def set_visual_palette(self, palette):
            """Recolor existing Coin materials; preserve topology, camera and pose."""
            from .visual_palette import DEFAULTS, valid_color
            updated = {key: value.lower() if valid_color(value) else default
                       for key, default in DEFAULTS.items()
                       for value in (palette.get(key, default),)}
            if updated == self._palette:
                return
            self._palette = updated
            self._sheet_edge_rgb = rgb(updated["SheetEdgeColor"])
            for collection in (self._sheet_materials, self._tool_materials, self._collision_materials):
                for material, role, shade, field in collection:
                    set_material(material, updated, role, shade, field)
            self._machine.set_visual_palette(updated)

        def set_sheet_edge_color(self, value):
            # Maintain the earlier public setter and preference key.
            rgb(value)
            self.set_visual_palette(dict(self._palette, SheetEdgeColor=value))

        def set_sheet_faces(self, faces, highlighted=(), transparency=0.0, *, placement=None):
            """Batch persistent panel/bend meshes by material, not by face.

            In a 10-bend model this reduces per-frame Python/Pivy calls
            from one coordinate write per polygon to roughly one write per
            material kind. SoIndexedFaceSet stores multiple polygons in
            one GPU mesh, with -1 marking the end of each polygon.
            """
            highlighted = dict(highlighted) if isinstance(highlighted,dict) else dict.fromkeys(highlighted,1)
            if placement != self._sheet_placement:
                if placement is not None:
                    self._sheet_motion.matrix.setValue(_sheet_matrix(coin, placement))
                else:
                    self._sheet_motion.matrix.setValue(coin.SbMatrix.identity())
                self._sheet_placement = placement
            if faces and self._detail_refresh_ref and not self._camera_timer.isActive():
                # Run only when a preview actually exists, including after
                # reopening its temporary native document.
                self._camera_timer.start()
            style = (highlighted, float(transparency))
            if isinstance(faces, tuple) and faces is self._last_faces and style == self._sheet_style:
                return
            groups = {}
            drawable_faces = 0
            for face in faces:
                # No invented filled surface across hole-bearing polygons.
                if len(face.vertices) < 3 or face.holes:
                    continue
                key = (face.kind, highlighted.get(face.identifier,0), float(transparency))
                groups.setdefault(key, []).append(face)
                drawable_faces += 1

            keys = sorted(groups)
            topology = tuple(
                (key, tuple(len(face.vertices) for face in groups[key]))
                for key in keys
            )
            if self._sheet_topology != topology:
                self._sheet_root.removeAllChildren()
                self._sheet_batches = {}
                self._sheet_edge_materials.clear()
                self._sheet_materials.clear()
                for key, lengths in topology:
                    kind, mark, alpha = key
                    node = coin.SoSeparator()
                    material = coin.SoMaterial()
                    edge = not mark and kind in _SHEET_EDGE_KINDS
                    if edge:
                        # Keep cut surfaces legible in a strict side view,
                        # independent of illumination/normal orientation.
                        light = coin.SoLightModel()
                        light.model = coin.SoLightModel.BASE_COLOR
                        node.addChild(light)
                        self._sheet_edge_materials.append(material)
                    self._bind_color(self._sheet_materials, material, sheet_role(kind, mark))
                    material.transparency.setValue(0.0 if mark else alpha)
                    coordinates = coin.SoCoordinate3()
                    geometry = coin.SoIndexedFaceSet()
                    indices = []
                    cursor = 0
                    for count in lengths:
                        indices.extend(range(cursor, cursor + count))
                        indices.append(-1)
                        cursor += count
                    geometry.coordIndex.setValues(
                        0, len(indices), indices
                    )
                    node.addChild(material)
                    node.addChild(coordinates)
                    node.addChild(geometry)
                    self._sheet_root.addChild(node)
                    self._sheet_batches[key] = coordinates
                self._sheet_topology = topology

            for key in keys:
                points = [
                    vertex for face in groups[key] for vertex in face.vertices
                ]
                self._sheet_batches[key].point.setValues(
                    0, len(points), points
                )

            self._last_sheet_face_count = drawable_faces
            self._last_faces = faces
            self._sheet_style = style
            if not self._initial_fit_done and faces:
                self.reset_camera()
                self._initial_fit_done = True

        def update_tools(self, tooling, ram_z, *, active_bend_length_mm=None, section_preview=None, transparency=0.0, virtual_spans=None, marks=None):
            punch = tooling.punch
            die = tooling.die
            # Never use the variable punch Z as part of the cache key.
            # Only punch geometry is driven by the Z stroke.
            punch_transform = tooling.punch_machine_transform
            die_transform = tooling.die_machine_transform
            key = (
                id(punch), id(die), getattr(tooling, "station_layout", None), getattr(tooling, "station_xm_mm", 0.), getattr(tooling, "die_length_override_mm", None), bool(tooling.visible), float(transparency),
                bool(tooling.match_active_bend_length),
                round(float((tooling.active_bend_length_mm if active_bend_length_mm is None
                             else active_bend_length_mm) or 0.0), 5)
                if tooling.match_active_bend_length else None,
                tuple(tooling.punch_section_offsets_xm),
                tuple(tooling.die_section_offsets_xm),
                tooling.punch_section_spans_xm,
                tooling.die_section_spans_xm,
                tuple((section_preview or {}).items()),
                tuple((virtual_spans or {}).items()), marks,
                round(float(punch_transform.tx), 5),
                tuple(die_transform.to_matrix_tuple()),
            )
            if key != self._tool_key:
                from freecad.bendseq.core.kinematics2d.physical_validation_25d import _source_path

                base_ram_z = float(tooling.ram_z_mm)
                tool_faces = ()
                native_meshes = ()
                if (tooling.visible and section_preview is None
                        and _source_path(punch) is not None and _source_path(die) is not None):
                    from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import native_tool_meshes
                    length = (tooling.active_bend_length_mm if active_bend_length_mm is None
                              else active_bend_length_mm)
                    virtual_length = float(length) if tooling.match_active_bend_length else None
                    native_meshes = tuple(native_tool_meshes(tooling, virtual_length))
                    base_ram_z = 0.0
                elif tooling.visible and getattr(tooling, "station_layout", None):
                    raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))
                elif tooling.visible:
                    tool_faces = profile_faces(tooling, active_bend_length_mm, marks,
                                               section_preview or virtual_spans)
                self._tool_root.removeAllChildren()
                self._tool_materials.clear()
                lighting = coin.SoLightModel()
                lighting.model = coin.SoLightModel.BASE_COLOR
                lighting.setOverride(True)
                self._tool_root.addChild(lighting)
                self._punch_motion = coin.SoTranslation()
                punch_root = coin.SoSeparator()
                punch_root.addChild(self._punch_motion)
                die_root = coin.SoSeparator()
                for kind, tool, triangles in native_meshes:
                    root = punch_root if kind == "punch" else die_root
                    spans = (virtual_spans or {}).get(kind)
                    groups = marked_sections(tool, triangles, spans, marks if kind == "punch" else None)
                    for section_index, span, facets, marked in groups:
                        group = coin.SoSeparator()
                        material = coin.SoMaterial()
                        role = "ConditionalColor" if marked else segment_role(kind, section_index)
                        self._bind_color(self._tool_materials, material, role)
                        opacity = (1.0 - float(transparency)) * (0.28 if marked else 1.0)
                        material.transparency.setValue(1.0 - opacity)
                        coordinates = coin.SoCoordinate3()
                        points = [(-y, x, z) for triangle in facets for x, y, z in triangle]
                        coordinates.point.setValues(0, len(points), points)
                        geometry = coin.SoFaceSet()
                        geometry.numVertices.setValues(0, len(facets), [3] * len(facets))
                        binding = coin.SoMaterialBinding()
                        binding.value = coin.SoMaterialBinding.OVERALL
                        group.addChild(binding)
                        material.setOverride(True)
                        group.addChild(material)
                        group.addChild(coordinates)
                        group.addChild(geometry)
                        root.addChild(group)
                        edges = section_boundary_edges(span, facets)
                        if edges:
                            outline = coin.SoSeparator()
                            ink = coin.SoMaterial()
                            self._bind_color(self._tool_materials, ink, "ToolOutlineColor")
                            ink.transparency.setValue(float(transparency))
                            ink.setOverride(True)
                            outline.addChild(ink)
                            style = coin.SoDrawStyle()
                            style.lineWidth = 2
                            outline.addChild(style)
                            coords = coin.SoCoordinate3()
                            vertices = [(-y, x, z) for edge in edges for x, y, z in edge]
                            coords.point.setValues(0, len(vertices), vertices)
                            lines = coin.SoLineSet()
                            lines.numVertices.setValues(0, len(edges), [2] * len(edges))
                            outline.addChild(coords)
                            outline.addChild(lines)
                            root.addChild(outline)
                for face in tool_faces:
                    node = _face_node(coin, face)
                    if node is None:
                        continue
                    if face.kind.endswith("_seam"):
                        role = "ToolOutlineColor"
                        self._bind_color(self._tool_materials, node.material, role, field="emissiveColor")
                    elif face.kind == "punch_conditional":
                        role = "ConditionalColor"
                    else:
                        role = segment_role(face.kind.split("_", 1)[0], face.section_index)
                    self._bind_color(self._tool_materials, node.material, role)
                    if face.kind == "punch_conditional":
                        node.material.transparency.setValue(1 - (1 - float(transparency)) * 0.28)
                    else:
                        node.material.transparency.setValue(float(transparency))
                    if face.kind.startswith("punch"):
                        punch_root.addChild(node.root)
                    else:
                        die_root.addChild(node.root)
                self._tool_root.addChild(die_root)
                self._tool_root.addChild(punch_root)
                self._tool_key = key
                self._tool_base_ram_z = base_ram_z
            self._punch_motion.translation.setValue(
                0.0, 0.0, float(ram_z) - self._tool_base_ram_z
            )

        def update_machine(self, library_root, tooling, ram_z, *, frame_visible,
                           gauge_stations, gauge_contact, project_clamp_config=None):
            frame_error = self._machine.update_frame(library_root, tooling, ram_z, frame_visible)
            if getattr(tooling, "station_layout", None):
                project_clamp_config = tooling.station_layout.config
            clamp_error = self._machine.update_clamps(library_root, project_config=project_clamp_config)
            gauge_error = self._machine.update_gauges(library_root, gauge_stations, gauge_contact)
            return tuple(error for error in (frame_error, clamp_error, gauge_error) if error)

        def set_collision_boxes(self, boxes):
            if not boxes and self._collision_count == 0:
                return
            self._collision_root.removeAllChildren()
            self._collision_materials.clear()
            self._collision_count = len(boxes)
            if not boxes:
                return
            from freecad.bendseq.core.kinematics2d.collision_groups import BOX_EDGES,bbox_corners
            for bound in boxes:
                corners_xyz = bound.get("corners_xyz") or bbox_corners(bound)
                if len(corners_xyz)!=8:
                    continue
                corners = tuple((-y,x,z) for x,y,z in corners_xyz)
                vertices = [corners[i] for edge in BOX_EDGES for i in edge]
                root = coin.SoSeparator()
                color = coin.SoBaseColor()
                self._bind_color(self._collision_materials, color,
                                 "ConditionalColor" if bound.get("conditional") else "CollisionColor",
                                 field="rgb")
                style = coin.SoDrawStyle()
                style.lineWidth.setValue(3.0)
                root.addChild(style)
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, len(vertices), vertices)
                segments = coin.SoLineSet()
                segments.numVertices.setValues(
                    0, len(vertices) // 2, [2] * (len(vertices) // 2)
                )
                root.addChild(color)
                root.addChild(coords)
                root.addChild(segments)
                self._collision_root.addChild(root)

        def reset_camera(self, *, whole_scene=False):
            """Fit current sheet explicitly, independent of Quarter navigation.

            Quarter.viewAll() can be a no-op if no navigation state machine
            is registered. Fit once after initial mesh, then leave the camera
            completely under user control until the next explicit Fit action.
            """
            faces = self._last_faces
            if self._sheet_placement is not None:
                from ..core.kinematics2d.preview_mesh_3d import transform_preview_faces
                faces = transform_preview_faces(faces, self._sheet_placement)
            points = [
                p for face in faces for p in face.vertices
            ]
            if whole_scene and not self._native:
                bounds = self._coin.SoGetBoundingBoxAction(self._coin.SbViewportRegion(640, 480))
                bounds.apply(self._root)
                box = bounds.getBoundingBox()
                if not box.isEmpty():
                    points = [box.getMin().getValue(), box.getMax().getValue()]
            if not points:
                return
            lo = [min(p[i] for p in points) for i in range(3)]
            hi = [max(p[i] for p in points) for i in range(3)]
            center = [(lo[i] + hi[i]) * 0.5 for i in range(3)]
            radius = max(
                ((hi[0]-lo[0])**2 + (hi[1]-lo[1])**2
                 + (hi[2]-lo[2])**2)**0.5 / 2.0, 1.0
            )
            distance = 3.5 * radius
            # Place the camera on a diagonal above the fixed machine origin,
            # with its target at the visible sheet centre for initial Fit.
            eye = tuple(c + distance*d for c, d in zip(center, EYE))
            rotation = orientation(self._coin)
            if self._native:
                if self._native_view is not None:
                    if hasattr(self._native_view, "getCameraNode"):
                        self._native_view.getCameraNode().orientation.setValue(rotation)
                    self._native_view.fitAll()
                    self._initial_fit_done = True
                    self._camera_sample = self._safe_camera_signature()
                return
            self._camera.position.setValue(*eye)
            self._camera.orientation.setValue(rotation)
            self._camera.focalDistance.setValue(distance)
            self._camera.nearDistance.setValue(max(0.01, radius * 0.01))
            self._camera.farDistance.setValue(max(1000.0, distance * 8.0))
            self._initial_fit_done = True
            self._camera_sample = self._safe_camera_signature()

    return CoinPreviewWidget(parent)
