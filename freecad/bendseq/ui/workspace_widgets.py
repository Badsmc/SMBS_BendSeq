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

        def __init__(self, parent=None, bend_click_callback=None):
            super().__init__(parent)
            self._bend_click_callback = bend_click_callback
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

        def reset_camera(self):
            scene = self.scene()
            if scene is None or scene.sceneRect().isEmpty():
                return
            self._zoom_steps = 0.0
            self.resetTransform()
            self.fitInView(scene.sceneRect(), QtCore.Qt.KeepAspectRatio)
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
            if (self._bend_click_callback is not None
                    and event.button() == QtCore.Qt.LeftButton):
                item = self.itemAt(event.pos())
                while item is not None:
                    bend_id = item.data(0)
                    if isinstance(bend_id, str) and bend_id.startswith("B"):
                        self._bend_click_callback(bend_id)
                        event.accept()
                        return
                    item = item.parentItem()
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

    class StagedOperationsTree(QtWidgets.QTreeWidget):
        def dropEvent(tree, event):
            owner = getattr(tree, "stage_drop_owner", None)
            if (owner is None or owner._closing
                    or owner.session is None
                    or owner._staged_dnd_pending
                    or owner._staged_dnd_in_progress
                    or owner.timer.isActive()
                    or owner.playing
                    or owner._task_progress_busy
                    or not owner.session.controller.has_stages):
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
