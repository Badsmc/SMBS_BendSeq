"""Qt widget types bound to the active FreeCAD Qt runtime."""
from __future__ import annotations

from collections import namedtuple

from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from .localization import tr, tr_message


def _button(widgets, label, callback, enabled=True):
    btn = widgets.QPushButton(label)
    btn.setEnabled(enabled)
    btn.clicked.connect(callback)
    return btn


def _playback_button(QtCore, widgets, label, callback, enabled=True):
    """FreeCAD-style compact toolbar control; keep existing signal handlers."""
    btn = widgets.QToolButton()
    btn.setAutoRaise(True)
    btn.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
    btn.setText(label)
    btn.setEnabled(enabled)
    btn.clicked.connect(callback)
    return btn


WorkspaceWidgets = namedtuple(
    "WorkspaceWidgets", "canvas status_label result_label operations_tree"
)


def workspace_widgets(QtCore, QtGui, QtWidgets):
    class Canvas(QtWidgets.QGraphicsView):
        """2D/3D zoomable viewer; optional 3D orbit controlled by parent Panel."""

        def __init__(self, parent=None, bend_click_callback=None, bend_theme_callback=None):
            super().__init__(parent)
            self._bend_click_callback = bend_click_callback
            from .flat_pattern import flat_colors
            self.setBackgroundBrush(QtGui.QBrush(QtGui.QColor(flat_colors()["canvas"])))
            self._bend_theme_callback = bend_theme_callback
            self._bend_targets = ()
            self._bend_editing = False
            self.setMouseTracking(True)
            self.viewport().setMouseTracking(True)
            app = QtWidgets.QApplication.instance()
            if app is not None and hasattr(app, "paletteChanged"):
                app.paletteChanged.connect(self._refresh_bend_theme)
            self.setFrameShape(QtWidgets.QFrame.NoFrame)
            self.setRenderHint(QtGui.QPainter.Antialiasing, True)
            self.setDragMode(QtWidgets.QGraphicsView.ScrollHandDrag)
            self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)
            self.setResizeAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
            self.setMinimumHeight(240)
            self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
            self._user_camera_modified = False
            self._zoom_steps = 0.0
            self._pan_last_pos = None
            self._pan_button = None
            self.setToolTip(
                tr("scroll_to_zoom_drag_with_the_middle_button_or")
            )

        @QtCore.Slot()
        def _refresh_bend_theme(self):
            if self._bend_theme_callback is not None:
                self._bend_theme_callback()

        def set_bend_targets(self, targets, editing):
            self._bend_targets = tuple(targets)
            self.set_bend_editing(editing)

        def set_bend_editing(self, editing):
            self._bend_editing = bool(editing)
            if not editing:
                self.viewport().unsetCursor()

        def bend_at(self, pos):
            """Badges are explicit targets; lines use nearest screen-space axis.

            Cosmetic QGraphicsLineItem hit shapes otherwise vary with zoom
            and overlapping invisible strokes can select an adjacent bend.
            """
            for item in self.items(pos):
                if item.data(1) == "bend_badge":
                    return item.data(0)
            best = None
            best_distance = 9.0 ** 2
            transform = self.viewportTransform()
            for bend_id, line in self._bend_targets:
                a, b = transform.map(line.p1()), transform.map(line.p2())
                dx, dy = b.x()-a.x(), b.y()-a.y()
                px, py = pos.x()-a.x(), pos.y()-a.y()
                denominator = dx*dx + dy*dy
                t = max(0., min(1., (px*dx+py*dy)/denominator)) if denominator else 0.
                d2 = (px-t*dx)**2 + (py-t*dy)**2
                if d2 <= best_distance and (best is None or d2 < best_distance):
                    best, best_distance = bend_id, d2
            return best

        def layout_bend_badges(self):
            """Stagger crowded labels along their own bend axis in screen space."""
            if not getattr(self, "_bend_targets", ()) or self.scene() is None:
                return
            badges = {item.data(0): item for item in self.scene().items()
                      if item.data(1) == "bend_badge"}
            occupied = []
            for bend_id, line in self._bend_targets:
                badge = badges.get(bend_id)
                if badge is None:
                    continue
                chosen = line.pointAt(.5)
                candidates = [badge.pos(), *(line.pointAt(f) for f in (.5, .32, .68, .16, .84))]
                for point in candidates:
                    screen = self.mapFromScene(point)
                    candidate = badge.boundingRect().translated(screen.x(), screen.y())
                    if not any(candidate.adjusted(-3,-3,3,3).intersects(rect) for rect in occupied):
                        chosen = point
                        break
                badge.setPos(chosen)
                screen = self.mapFromScene(chosen)
                occupied.append(badge.boundingRect().translated(screen.x(), screen.y()))

        def reset_camera(self):
            scene = self.scene()
            if scene is None or scene.sceneRect().isEmpty():
                return
            self._zoom_steps = 0.0
            self.resetTransform()
            self.fitInView(scene.sceneRect(), QtCore.Qt.KeepAspectRatio)
            self.layout_bend_badges()
            # Explicit Fit establishes a new camera selected by the user.
            # Never auto-fit it again during bending or a viewport resize.
            self._user_camera_modified = True

        def update_scene_bounds(self, bounds):
            """Keep the operator's camera fixed across every render tick.

            QGraphicsView derives scroll ranges and pixel alignment from
            sceneRect. Calling setSceneRect() followed by centerOn() at
            30-40 Hz causes cumulative camera drift, even when the requested
            center is numerically unchanged. Once the user zooms, pans, or
            presses Fit, never touch sceneRect or camera here again.
            Geometry may move inside the fixed machine-coordinate view.
            Only explicit user navigation is allowed to change the camera.
            """
            scene = self.scene()
            if scene is None:
                return
            if self._user_camera_modified:
                return
            # Avoid redundant Qt scroll-range updates for unchanged bounds.
            if scene.sceneRect() != bounds:
                scene.setSceneRect(bounds)

        def wheelEvent(self, event):
            delta = event.angleDelta().y()
            if delta == 0:
                event.ignore()
                return
            steps = delta / 120.0
            next_steps = self._zoom_steps + steps
            if not -35.0 <= next_steps <= 35.0:
                event.accept()
                return
            self.scale(1.15 ** steps, 1.15 ** steps)
            self._zoom_steps = next_steps
            self.layout_bend_badges()
            self._user_camera_modified = True
            event.accept()

        def mousePressEvent(self, event):
            # Middle-drag or Ctrl+LMB pans without selecting bend lines.
            pan_button = (
                event.button() == QtCore.Qt.MiddleButton
                or (
                    event.button() == QtCore.Qt.LeftButton
                    and bool(event.modifiers() & QtCore.Qt.ControlModifier)
                )
            )
            if pan_button:
                self._pan_last_pos = event.pos()
                self._pan_button = event.button()
                self.setCursor(QtCore.Qt.ClosedHandCursor)
                event.accept()
                return
            if (self._bend_click_callback is not None and self._bend_editing
                    and event.button() == QtCore.Qt.LeftButton):
                bend_id = self.bend_at(event.pos())
                if bend_id is not None:
                    self._bend_click_callback(bend_id)
                    event.accept()
                    return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event):
            if self._pan_last_pos is not None:
                pos = event.pos()
                delta = pos - self._pan_last_pos
                self._pan_last_pos = pos
                if delta.x() or delta.y():
                    tr = self.transform()
                    # Viewer transforms only scale; convert viewport
                    # pixels to scene units to make pan speed invariant
                    # under mouse-wheel zoom, in both axes.
                    sx, sy = float(tr.m11()), float(tr.m22())
                    if abs(sx) > 1e-10 and abs(sy) > 1e-10:
                        self.translate(delta.x() / sx, delta.y() / sy)
                        self._user_camera_modified = True
                event.accept()
                return
            if self._bend_editing:
                if self.bend_at(event.pos()) is not None:
                    self.viewport().setCursor(QtCore.Qt.PointingHandCursor)
                else:
                    self.viewport().unsetCursor()
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            if (self._pan_last_pos is not None
                    and event.button() == self._pan_button):
                self._pan_last_pos = None
                self._pan_button = None
                self.unsetCursor()
                event.accept()
                return
            super().mouseReleaseEvent(event)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if not self._user_camera_modified and self.scene() is not None:
                if not self.scene().sceneRect().isEmpty():
                    self.fitInView(self.scene().sceneRect(), QtCore.Qt.KeepAspectRatio)
            self.layout_bend_badges()

    class TaskLabel(QtWidgets.QLabel):
        def __init__(self, workspace, message):
            super().__init__(tr_message(message), workspace)
            self._workspace = workspace

        def setText(self, message):
            visible = tr_message(message)
            super().setText(visible)
            self.setToolTip(visible)
            if hasattr(self, "_workspace"):
                self.notify(visible)

    class TaskStatusLabel(TaskLabel):
        def notify(self, visible):
            self._workspace._on_task_status_change(visible)

    class TaskPhysicalResultLabel(TaskLabel):
        def notify(self, visible):
            self._workspace._on_physical_result_change(visible)

    class BendLabel(QtWidgets.QStyledItemDelegate):
        def initStyleOption(self, option, index):
            super().initStyleOption(option, index)
            # Omit the description before Qt elides part of the operation ID.
            if option.rect.width() < option.fontMetrics.horizontalAdvance(
                    option.text) + option.decorationSize.width() + 16:
                option.text = option.text.partition(" · ")[0]

    class StagedOperationsTree(QtWidgets.QTreeWidget):
        def configure_columns(self):
            self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Expanding)
            self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
            self.setTextElideMode(QtCore.Qt.ElideRight)
            # ScrollBarAlwaysOff prevents painting the scrollbar, but Qt
            # 6 can still update its *range* after the viewport has shrunk
            # for a vertical scrollbar. This leaves an invisible scroll
            # offset (e.g. one scrollbar width) even when the header fits.
            # Keep horizontal movement disabled, including keyboard and
            # selection-driven scrolling. The table allocates all visible
            # sections within the viewport instead.
            if not getattr(self, "_fit_scroll_connected", False):
                self.horizontalScrollBar().rangeChanged.connect(self._keep_horizontal_fixed)
                self._fit_scroll_connected = True
            self.setItemDelegateForColumn(1, BendLabel(self))
            header = self.header()
            header.setTextElideMode(QtCore.Qt.ElideRight)
            header.setStretchLastSection(False)
            header.setMinimumSectionSize(1)
            header.setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
            labels = self.headerItem()
            for col in range(self.columnCount()):
                if not labels.toolTip(col):
                    labels.setToolTip(col, labels.text(col))
            for col, title in ((0, "№"), (5, "F"), (6, "S")):
                labels.setText(col, title)
            from ..icon_theme import action_icon
            for col, name in ((9, "btn_prebend_add.svg"), (10, "btn_tooling.svg")):
                labels.setData(col, QtCore.Qt.AccessibleTextRole, labels.text(col))
                labels.setText(col, "")
                labels.setIcon(col, action_icon(name))
            self._fit_columns()

        @QtCore.Slot(int, int)
        def _keep_horizontal_fixed(self, minimum=0, maximum=0):
            if getattr(self,"expanded_fields",False):
                return
            if minimum != 0 or maximum != 0:
                self.horizontalScrollBar().setRange(0, 0)
            if self.header().offset():
                self.header().setOffset(0)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            # The viewport shrinks when the vertical scrollbar appears, even
            # when FreeCAD hasn't resized the surrounding Tasks dock.
            if self.columnCount() >= 11:
                self._fit_columns()

        def _fit_columns(self):
            width = self.viewport().width()
            if width <= 0:
                return
            fm = self.fontMetrics()
            icon = self.style().pixelMetric(QtWidgets.QStyle.PM_SmallIconSize)
            folding = getattr(self, "_folding_columns", False)
            # Budget the action cells independently of translated row text.
            actions = 2 * (icon + 10) + 3
            tooling = icon + fm.horizontalAdvance("✓ 180°") + 16
            turn = fm.horizontalAdvance("180°") + 12
            code = icon + fm.horizontalAdvance("B01.1") + 16
            step = fm.horizontalAdvance("99") + 8
            number = fm.horizontalAdvance("+180.0°") + 12
            # Narrow panes give up the optional step number before the ID.
            turn = min(turn, max(24, width - actions - (icon + 10) - code))
            tooling = min(tooling, max(icon + 10, width - actions - turn - code))
            sizes = {2: turn, 9: actions, 10: tooling}
            remaining = width - sum(sizes.values())
            # The bend cell retains its check badge and a tooltip with the
            # full row. Restore optional columns as space becomes available.
            optional = (((0,), step), ((3,), number), ((4,), number),
                                  ((5, 6), number), ((7,), number + 24), ((8,), number))
            if folding:
                optional = (((3,), number), ((4,), number), ((5,), number),
                            ((0,), step), ((7,), number + 24))
            for columns, size in optional:
                if remaining < code + size * len(columns):
                    break
                for col in columns:
                    sizes[col] = size
                    remaining -= size
            if 7 in sizes:
                extra = (remaining - code) // 2
                sizes[7] += extra
                remaining -= extra
            sizes[1] = max(1, remaining)
            if remaining < 1:
                # A dock mid-collapse may briefly be narrower than the buttons.
                for col in (10, 9, 2):
                    reduction = min(1 - remaining, sizes[col] - 1)
                    sizes[col] -= reduction
                    remaining += reduction
            expanded = getattr(self,"expanded_fields",False)
            self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded if expanded else QtCore.Qt.ScrollBarAlwaysOff)
            if expanded:
                sizes = {0:step,1:code+64,2:turn,3:number,4:number,5:number,
                         7:180,9:actions,10:tooling,12:140}
                if not folding:
                    sizes.update({6:number,8:100,11:number,13:140})
            for col in getattr(self,"hidden_fields",()):
                sizes.pop(col,None)
            for col in range(self.columnCount()):
                self.setColumnHidden(col, col not in sizes)
                if col in sizes and self.columnWidth(col) != sizes[col]:
                    self.setColumnWidth(col, sizes[col])
            scrollbar = self.horizontalScrollBar()
            self._keep_horizontal_fixed(scrollbar.minimum(), scrollbar.maximum())

        def dropEvent(tree, event):
            owner = getattr(tree, "stage_drop_owner", None)
            if (owner is None or owner._closing
                    or owner.session is None
                    or owner._staged_dnd_pending
                    or owner._staged_dnd_in_progress
                    or owner.timer.isActive()
                    or owner.playing
                    or owner._task_progress_busy
                    or owner._manual_selection_enabled):
                event.ignore()
                return
            # Ignore selection/redraw events while Qt owns the
            # native move. Rebuilding QTreeWidget/QToolButton
            # children inside dropEvent can invalidate C++ items.
            owner._staged_dnd_in_progress = True
            _desktop_debug_event(
                "STAGED_DROP_BEGIN",
                current_order=[
                    step.operation_id
                    for step in owner.session.controller.operation_steps
                ],
            )
            try:
                super().dropEvent(event)
                accepted = event.isAccepted()
            finally:
                owner._staged_dnd_in_progress = False
            if accepted:
                owner._on_staged_operations_dropped()

    return WorkspaceWidgets(Canvas, TaskStatusLabel, TaskPhysicalResultLabel, StagedOperationsTree)
