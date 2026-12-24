"""The real Simulation Tasks footer retains the collision navigator."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from freecad.bendseq.commands.workspace_runtime import _qt
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus


class CollisionViewButtonTests(unittest.TestCase):
    def test_simulation_button_lifecycle(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            import FreeCAD
            _, _, qt = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        app = qt.QApplication.instance() or qt.QApplication([])
        from freecad.bendseq.commands.pressbrake_2d import _PreviewPanel
        from freecad.bendseq.commands.workspace_windows import show_workspace_controls
        viewer = qt.QWidget()
        viewer._available, viewer._native = True, False
        viewer.clear_preview = Mock()
        with patch("freecad.bendseq.ui.coin3d_viewer.create_coin_viewer", return_value=viewer):
            workspace = _PreviewPanel()
        self.addCleanup(workspace.deleteLater)
        host = Mock()
        host.Control.activeDialog.return_value = None
        host.Control.showDialog.return_value = None
        with patch.dict("sys.modules", {"FreeCADGui": host}):
            panel = show_workspace_controls(workspace, tab=1)
        self.addCleanup(panel.form.close)
        self.addCleanup(panel.closed)
        panel.form.resize(320, 540)
        panel.form.show()
        app.processEvents()
        button = workspace.mesh_show_collision_btn
        self.assertEqual(button.objectName(), "SMBS_ShowMeshCollisions")
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isEnabled())
        self.assertEqual(button.text(), tr("mesh_view_mode"))

        workspace.session = SimpleNamespace(playback_status=PlaybackStatus.PAUSED,
                                            bend_order=("B01",))
        workspace._current_mesh_evidence = Mock(return_value=True)
        workspace._mesh_view_groups = Mock(return_value=(({},), ({},)))
        workspace._stop_timer = Mock()
        workspace._open_coin_preview = Mock()
        workspace._mesh_preview_identity = Mock(return_value=("current",))
        workspace._set_collision_views(({"bend":"B01"},))
        self.assertFalse(button.isEnabled())  # not yet published
        workspace._publish_mesh_evidence()
        self.assertTrue(button.isEnabled())
        for expected in (0, 1, None):
            button.click()
            self.assertEqual(workspace._mesh_collision_index, expected)
        self.assertEqual(workspace._open_coin_preview.call_count, 3)
        self.assertEqual(button.text(), tr("mesh_view_mode"))

        # Rejected trial evidence remains distinguishable from mounted tools.
        workspace._set_collision_views(({"bend":"B01"},), {"B01": object()})
        workspace._publish_mesh_evidence()
        self.assertIn(tr("rejected"), button.text())
        workspace._task_progress_busy = True
        workspace._sync_collision_view_button()
        self.assertFalse(button.isEnabled())
        workspace._task_progress_busy = False
        workspace._sync_collision_view_button()
        self.assertTrue(button.isEnabled())
        workspace._current_mesh_evidence.return_value = False
        button.click()
        self.assertEqual(workspace._open_coin_preview.call_count, 3)
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isEnabled())
        self.assertFalse(workspace._mesh_collision_hits)
        workspace._task_stack.setCurrentWidget(workspace._page_tooling)
        self.assertTrue(button.isHidden())
        workspace._task_stack.setCurrentWidget(workspace._page_simulation)
        self.assertTrue(button.isVisible())
        panel.closed()
        self.assertTrue(button.isHidden())
        workspace.session = None
        with patch.dict("sys.modules", {"FreeCADGui": host}):
            reopened = show_workspace_controls(workspace, tab=1)
        self.addCleanup(reopened.form.close)
        self.addCleanup(reopened.closed)
        reopened.form.show()
        app.processEvents()
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isEnabled())
