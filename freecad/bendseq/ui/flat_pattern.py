"""Theme-aware flat pattern scene and bend-order badges."""
from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from .localization import tr
from .pressbrake_theme import theme_colors, DARK


FLAT_LIGHT = dict(canvas="#E8ECF1", sheet="#FFFFFF", outline="#727E8D",
                  pending="#0059AD", numbered="#075A63", active="#9A4A00",
                  badge="#FFFFFF", ink="#202124")
FLAT_DARK = dict(canvas="#1B1D21", sheet="#30353D", outline="#8794A5",
                 pending="#90BCFF", numbered="#78D9D5", active="#FFC372",
                 badge="#24272D", ink="#F3F4F6")


def flat_colors(overrides=None):
    from .visual_palette import read_flat_palette
    base = FLAT_DARK if theme_colors() is DARK else FLAT_LIGHT
    if overrides is None:
        overrides = read_flat_palette()
    return dict(base, **overrides) if overrides else base


def line_spacings(connections):
    """Nearest parallel line on each side, restricted to the common length."""
    from math import hypot
    seen = set()
    for i,first in enumerate(connections):
        (x,y),(xx,yy) = first.axis_xy
        length = hypot(xx-x,yy-y)
        if length<1.e-7:
            continue
        u,v = (xx-x)/length,(yy-y)/length
        nearest = {}
        for j,second in enumerate(connections):
            if i==j:
                continue
            projections = [((a-x)*u+(b-y)*v,(b-y)*u-(a-x)*v) for a,b in second.axis_xy]
            (s,h),(t,k) = sorted(projections)
            lo,hi = max(0.,s),min(length,t)
            if hi-lo<1.e-6 or abs(h-k)>1.e-5 or abs(h)<1.e-6:
                continue
            at = lo+(hi-lo)*.31
            side = h>0
            if side not in nearest or abs(h)<nearest[side][0]:
                a,b = x+at*u,y+at*v
                nearest[side] = abs(h),j,(a,b),(a-v*h,b+u*h)
        for mm,j,a,b in nearest.values():
            pair = tuple(sorted((i,j)))
            if pair not in seen:
                seen.add(pair)
                yield a,b,mm


def flat_pattern_mixin(QtCore, QtGui, QtWidgets):
    class BendBadge(QtWidgets.QGraphicsItem):
        """One constant-screen-size item; no independent child labels or timers."""
        def __init__(self):
            super().__init__()
            self.setFlag(QtWidgets.QGraphicsItem.ItemIgnoresTransformations)
            self._rect = QtCore.QRectF()
            self._text = self._caption = ""
            self._font = QtGui.QFont()
            self._ink = self._fill = self._edge = QtGui.QColor()

        def text(self):
            # Keep the canonical operation number separate from its display caption.
            return self._text

        def set_badge(self, number, caption, ink, fill, edge, bold):
            self.prepareGeometryChange()
            self._text, self._caption = number, caption
            self._font = QtGui.QFont(QtWidgets.QApplication.font())
            self._font.setBold(bold)
            fm = QtGui.QFontMetricsF(self._font)
            width = fm.horizontalAdvance(caption) + 12
            height = fm.height() + 6
            self._rect = QtCore.QRectF(-width/2, -height/2, width, height)
            self._ink, self._fill, self._edge = map(QtGui.QColor, (ink, fill, edge))
            self.update()

        def boundingRect(self):
            return self._rect.adjusted(-1, -1, 1, 1)

        def paint(self, painter, option, widget=None):
            painter.save()
            painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
            painter.setFont(self._font)
            painter.setPen(QtGui.QPen(self._edge, 1))
            painter.setBrush(self._fill)
            painter.drawRoundedRect(self._rect, 6, 6)
            painter.setPen(self._ink)
            painter.drawText(self._rect, QtCore.Qt.AlignCenter, self._caption)
            painter.restore()

    class FlatPattern:
        def _create_flat_scene(self):
            self._flat_scene = QtWidgets.QGraphicsScene(self._flat_view)
            self._flat_view.setScene(self._flat_scene)
            self._set_flat_background(self._flat_scene, flat_colors())
            return self._flat_scene

        def _set_flat_background(self, scene, colors):
            # A QGraphicsView inherits FreeCAD's stylesheet, but its canvas is
            # painted by the scene. Set BOTH brushes explicitly so a detached
            # program window never reveals an inherited white background.
            brush = QtGui.QBrush(QtGui.QColor(colors["canvas"]))
            if scene.backgroundBrush() != brush:
                scene.setBackgroundBrush(brush)
            if self._flat_view.backgroundBrush() != brush:
                self._flat_view.setBackgroundBrush(brush)

        def set_flat_palette(self, overrides):
            self._flat_palette = dict(overrides)
            self._draw_flat_pattern(reset_camera=False)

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
            if not hasattr(self, "_flat_palette"):
                from .visual_palette import read_flat_palette
                self._flat_palette = read_flat_palette()
            colors = flat_colors(self._flat_palette)
            self._set_flat_background(scene, colors)
            self._flat_drawn_operation_ids = ()
            if self.session is None:
                self._flat_render_cache = None
                scene.clear()
                notice = scene.addSimpleText(tr("flat_pattern_not_loaded"))
                notice.setBrush(QtGui.QBrush(QtGui.QColor(colors["ink"])))
                scene.setSceneRect(notice.sceneBoundingRect().adjusted(-10,-10,10,10))
                if hasattr(view, "set_bend_targets"):
                    view.set_bend_targets((), False)
                refresh = getattr(self, "_refresh_sequence_strip", None)
                if refresh:
                    refresh()
                return

            # Contours and axes are fixed during order editing. Retain all
            # scene items and the camera while changing presentation only.
            meshes = getattr(self.session.unfold_data, "panel_meshes", None)
            connections = self.session.panel_build.connections
            sources = (scene, self.session, self.session.panel_vertices_xy, meshes, connections)
            cache = getattr(self, "_flat_render_cache", None)
            if (reset_camera or cache is None
                    or any(a is not b for a, b in zip(sources, cache[0]))
                    or (cache[1] and not self._qt_is_valid(cache[1][0][0]))):
                self._flat_render_cache = None
                scene.clear()
                contours = self._add_flat_contours(scene, meshes or {}, colors)
                items = []
                for conn in connections:
                    (x1, y1), (x2, y2) = conn.axis_xy
                    axis = float(x1), -float(y1), float(x2), -float(y2)
                    line = scene.addLine(*axis)
                    hit_pen = QtGui.QPen(QtGui.QColor(0, 0, 0, 0))
                    hit_pen.setWidth(13)
                    hit_pen.setCosmetic(True)
                    hit = scene.addLine(*axis, hit_pen)
                    label = BendBadge()
                    scene.addItem(label)
                    label.setPos((axis[0]+axis[2])/2, (axis[1]+axis[3])/2)
                    label.setData(1, "bend_badge")
                    for item, z in ((line, 10), (hit, 12), (label, 15)):
                        item.setData(0, conn.bend_id)
                        item.setZValue(z)
                    items.append((line, hit, label))
                if getattr(self,"_line_dimensions",False):
                    for a,b,mm in line_spacings(connections):
                        pen = QtGui.QPen(QtGui.QColor(colors["active"]))
                        pen.setCosmetic(True)
                        marker = scene.addLine(a[0],-a[1],b[0],-b[1],pen)
                        marker.setZValue(7)
                        size = scene.addSimpleText(f"{mm:.2f} mm")
                        size.setFlag(QtWidgets.QGraphicsItem.ItemIgnoresTransformations,True)
                        size.setBrush(QtGui.QBrush(QtGui.QColor(colors["active"])))
                        size.setPos((a[0]+b[0])/2,-(a[1]+b[1])/2)
                        size.setZValue(8)
                bounds = QtCore.QRectF()
                for item in (*contours, *(entry[0] for entry in items)):
                    bounds = bounds.united(item.sceneBoundingRect())
                # Badges have screen-space dimensions, not millimetres. They
                # must never enlarge scene bounds or move the operator's camera.
                padding = max(10.0, max(bounds.width(), bounds.height()) * .08)
                self._flat_render_cache = (sources, items, {}, contours,
                    bounds.adjusted(-padding, -padding, padding, padding))
                if hasattr(view, "set_bend_targets"):
                    view.set_bend_targets(tuple((c.bend_id, l.line()) for c,(l,_,_) in zip(connections,items)),
                                          self._manual_selection_enabled)
            _, items, styles, contours, bounds = self._flat_render_cache
            if styles.get("theme") != colors:
                pen = self._flat_outline_pen(colors)
                for item in contours:
                    item.setPen(pen)
                    item.setBrush(QtGui.QBrush(QtGui.QColor(colors["sheet"])))
                styles["theme"] = colors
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
            operation_labels = operation_numbers(steps)
            active_step = controller.operation_at(self.session.active_bend_index)
            layout_changed = False
            for i, conn in enumerate(connections):
                bend_id = conn.bend_id
                entries = operation_labels.get(bend_id, ())
                chosen = bool(entries)
                active = chosen and (
                    active_step.bend_id == bend_id
                    if staged or not self._manual_selection_enabled
                    else bool(steps) and steps[-1].bend_id == bend_id
                )
                role = "active" if active else "numbered" if chosen else "pending"
                color = colors[role]
                number = "/".join(str(index) for index,_ in entries) if chosen else ""
                tooltip = ("\n".join(f"{index}. {step.operation_id} · {names[step.kind]} {step.target_angle_deg:+.2f}°"
                            for index,step in entries) if staged and chosen else
                           f"{number + '. ' if chosen else ''}{bend_id} {conn.angle_deg:+.1f}°")
                caption = f"{number} · {bend_id}" if chosen else f"{bend_id} {conn.angle_deg:+.0f}°"
                # A numbered badge remains a number even when the colour
                # cannot be distinguished; green/amber are not collision verdicts.
                style = (role, color, colors["badge"], tooltip, caption)
                if styles.get(i) == style:
                    continue
                previous = styles.get(i)
                layout_changed |= previous is None or previous[-1] != caption
                line, hit, label = items[i]
                pen = QtGui.QPen(QtGui.QColor(color))
                pen.setWidthF(2.6 if active else 1.8)
                pen.setStyle(QtCore.Qt.SolidLine if chosen else QtCore.Qt.DashLine)
                pen.setCosmetic(True)
                line.setPen(pen)
                label.set_badge(number if chosen else caption, caption, color,
                                colors["badge"], color, chosen)
                for item in (line, hit, label):
                    item.setToolTip(tooltip)
                styles[i] = style
            if hasattr(view, "set_bend_editing"):
                view.set_bend_editing(self._manual_selection_enabled)
            # Explicit new-part loading must fit the new geometry, even if the
            # preceding part had a user-selected zoom or pan.
            if reset_camera:
                view._user_camera_modified = False
            self._flat_view.update_scene_bounds(bounds)
            if layout_changed and hasattr(view, "layout_bend_badges"):
                view.layout_bend_badges()
            if reset_camera and not self._flat_view._user_camera_modified:
                self._flat_view.reset_camera()
            refresh = getattr(self, "_refresh_sequence_strip", None)
            if refresh:
                refresh()

        def _flat_outline_pen(self, colors):
            pen = QtGui.QPen(QtGui.QColor(colors["outline"]))
            pen.setWidthF(1)
            pen.setCosmetic(True)
            return pen

        def _add_flat_contours(self, scene, meshes, colors):
            polygon_pen = self._flat_outline_pen(colors)
            fill = QtGui.QBrush(QtGui.QColor(colors["sheet"]))
            items = []
            for panel_id, vertices in self.session.panel_vertices_xy.items():
                if panel_id in meshes:
                    path = QtGui.QPainterPath()
                    path.setFillRule(QtCore.Qt.OddEvenFill)
                    for ring in meshes[panel_id][1]:
                        path.addPolygon(QtGui.QPolygonF([
                            QtCore.QPointF(x, -y) for x, y in ring
                        ]))
                        path.closeSubpath()
                    items.append(scene.addPath(path, polygon_pen, fill))
                    continue
                if len(vertices) < 3:
                    continue
                poly = QtGui.QPolygonF([
                    QtCore.QPointF(float(x), -float(y))
                    for x, y in vertices
                ])
                items.append(scene.addPolygon(poly, polygon_pen, fill))
            for item in items:
                item.setZValue(0)
            return items

    return FlatPattern
