"""Qt flat pattern scene and bend labels."""
from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from .localization import tr


def flat_pattern_mixin(QtCore, QtGui, QtWidgets):
    class FlatPattern:
        def _create_flat_scene(self):
            self._flat_scene = QtWidgets.QGraphicsScene(self._flat_view)
            self._flat_view.setScene(self._flat_scene)
            return self._flat_scene

        def _draw_flat_pattern(self, reset_camera=False):
            view = getattr(self, "_flat_view", None)
            if self._closing or view is None or not self._qt_is_valid(view):
                _desktop_debug_event("FLAT_PATTERN_DRAW_SKIPPED", qt_state=self._qt_debug_state())
                return
            scene = view.scene()
            if scene is None or not self._qt_is_valid(scene):
                scene = self._create_flat_scene()
                self._trace_event("FLAT_PATTERN_SCENE_RECREATED", qt_state=self._qt_debug_state())
            self._flat_scene = scene
            self._flat_drawn_operation_ids = ()
            if self.session is None:
                self._flat_render_cache = None
                scene.clear()
                scene.addSimpleText(tr("flat_pattern_not_loaded")).setBrush(view.palette().text())
                return

            # Contours and axes are fixed during order editing. Keep only the
            # active part's items. A replacement scene owns new Qt objects.
            meshes = getattr(self.session.unfold_data, "panel_meshes", None)
            connections = self.session.panel_build.connections
            sources = (scene, self.session, self.session.panel_vertices_xy, meshes, connections)
            cache = getattr(self, "_flat_render_cache", None)
            if (reset_camera or cache is None
                    or any(a is not b for a, b in zip(sources, cache[0]))
                    or (cache[1] and not self._qt_is_valid(cache[1][0][0]))):
                self._flat_render_cache = None
                scene.clear()
                self._add_flat_contours(scene, meshes or {})
                items = []
                for conn in connections:
                    (x1, y1), (x2, y2) = conn.axis_xy
                    axis = float(x1), -float(y1), float(x2), -float(y2)
                    line = scene.addLine(*axis)
                    hit_pen = QtGui.QPen(QtGui.QColor(0, 0, 0, 0))
                    hit_pen.setWidth(13)
                    hit_pen.setCosmetic(True)
                    hit = scene.addLine(*axis, hit_pen)
                    label = scene.addSimpleText("")
                    label.setFlag(QtWidgets.QGraphicsItem.ItemIgnoresTransformations)
                    label.setPos((axis[0]+axis[2])/2, (axis[1]+axis[3])/2)
                    for item, z in ((line, 10), (hit, 12), (label, 15)):
                        item.setData(0, conn.bend_id)
                        item.setZValue(z)
                    items.append((line, hit, label))
                self._flat_render_cache = (sources, items, {})
            _, items, styles = self._flat_render_cache
            from freecad.bendseq.ui.flat_sequence_order import displayed_operations, operation_numbers
            controller = self.session.controller
            staged = controller.has_stages
            steps = displayed_operations(controller,
                manual_prefix=self._manual_sequence_prefix,
                editing=self._manual_selection_enabled,
                catalog_prefix=self._preview_only_planar_order or ())
            self._flat_drawn_operation_ids = tuple(step.operation_id for step in steps)
            names = ({"PREBEND": tr("prebend_a2eedeaa"), "FINISH": tr("finish_bend_34eca2bf"),
                      "SINGLE": tr("bend_c27b8b99")} if staged else {})
            operation_labels = {
                bid: [f"{index}. {step.operation_id} · {names[step.kind]} {step.target_angle_deg:+.2f}°"
                      if staged else str(index) for index,step in entries]
                for bid,entries in operation_numbers(steps).items()
            }
            active_step = controller.operation_at(self.session.active_bend_index)
            for i, conn in enumerate(connections):
                bend_id = conn.bend_id
                chosen = bend_id in operation_labels
                active = chosen and (
                    active_step.bend_id == bend_id
                    if staged or not self._manual_selection_enabled
                    else bool(steps) and steps[-1].bend_id == bend_id
                )
                color = "#a54400" if active else ("#12633b" if chosen else "#204e89")
                tooltip = (
                    "\n".join(operation_labels.get(bend_id, ())) if staged
                    else "{}{} {:+.1f}°".format(
                        (" / ".join(operation_labels[bend_id]) + ". ") if chosen else "",
                        bend_id, conn.angle_deg)
                )
                number = ("\n".join(operation_labels[bend_id]) if chosen
                          else "{} {:+.0f}°".format(bend_id, conn.angle_deg))
                style = (color, tooltip, number)
                if styles.get(i) == style:
                    continue
                line, hit, label = items[i]
                pen = QtGui.QPen(QtGui.QColor(color))
                pen.setWidthF(2.3 if active else 1.4)
                pen.setCosmetic(True)
                line.setPen(pen)
                label.setText(number)
                label.setBrush(QtGui.QBrush(QtGui.QColor(color)))
                for item in (line, hit, label):
                    item.setToolTip(tooltip)
                styles[i] = style
            bounds = scene.itemsBoundingRect().adjusted(-10, -10, 10, 10)
            self._flat_view.update_scene_bounds(bounds)
            if reset_camera and not self._flat_view._user_camera_modified:
                self._flat_view.reset_camera()

        def _add_flat_contours(self, scene, meshes):
            polygon_pen = QtGui.QPen(QtGui.QColor("#738194"))
            polygon_pen.setWidthF(0.35)
            fill = QtGui.QBrush(QtGui.QColor("#e7edf2"))
            for panel_id, vertices in self.session.panel_vertices_xy.items():
                if panel_id in meshes:
                    path = QtGui.QPainterPath()
                    path.setFillRule(QtCore.Qt.OddEvenFill)
                    for ring in meshes[panel_id][1]:
                        path.addPolygon(QtGui.QPolygonF([
                            QtCore.QPointF(x, -y) for x, y in ring
                        ]))
                        path.closeSubpath()
                    scene.addPath(path, polygon_pen, fill).setZValue(0)
                    continue
                if len(vertices) < 3:
                    continue
                poly = QtGui.QPolygonF([
                    QtCore.QPointF(float(x), -float(y))
                    for x, y in vertices
                ])
                scene.addPolygon(poly, polygon_pen, fill).setZValue(0)

    return FlatPattern
