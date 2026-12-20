"""Regression checks for workspace editing and part changes."""
import sys
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.commands import workspace_diagnostics, task_status
from freecad.bendseq.commands.workspace_layout import workspace_layout_mixin
from freecad.bendseq.commands.part_loading import part_loading_mixin
from freecad.bendseq.commands.staged_operations import staged_operations_mixin
from freecad.bendseq.commands.loading_orientation import loading_orientation_mixin


class WorkspaceEditing(unittest.TestCase):
    def test_failed_load_keeps_current_session(self):
        retire = Mock()
        load = Mock(return_value=("warning", None, "Select a part"))
        panel = part_loading_mixin(Mock(), load, Mock(), retire)()
        session = panel.session = object()
        panel.status = Mock()
        with patch.dict(sys.modules, {"FreeCAD": Mock(), "FreeCADGui": Mock()}):
            panel.load_part(selection=[], document=Mock())
        self.assertIs(panel.session, session)
        retire.assert_not_called()
        panel.status.setText.assert_called_once_with("Select a part")

    def test_compact_columns_restore(self):
        panel = workspace_layout_mixin(None, None, None, None)()
        panel.operations = Mock()
        for width, hidden in ((589, True), (590, False)):
            panel._apply_context_width(width)
            for column in (3, 4, 5, 6):
                panel.operations.setColumnHidden.assert_any_call(column, hidden)

    def test_disabled_diagnostics_and_search_need_no_widgets(self):
        panel = workspace_diagnostics.workspace_diagnostics_mixin(None, None, None, __file__, Mock(), Mock())()
        with patch.object(workspace_diagnostics, "is_debug_log_enabled", return_value=False):
            panel._start_motion_trace()
            panel._trace_drawn_frame(None, 0)
            self.assertEqual(panel._qt_debug_state(), {})
        with patch.object(task_status, "is_fast_search_enabled", return_value=False):
            task_status.task_status_mixin(None, None)()._set_task_result("FAST", "idle", "")

    def test_pending_drop_schedules_only_once(self):
        qt = Mock()
        panel = staged_operations_mixin(qt, None, None, None)()
        panel._closing = panel._staged_dnd_pending = panel._staged_dnd_in_progress = False
        panel._on_staged_operations_dropped()
        panel._on_staged_operations_dropped()
        qt.QTimer.singleShot.assert_called_once_with(50, panel._apply_staged_drop)

    def test_orientation_subset_keeps_false(self):
        panel = loading_orientation_mixin(None, None, 2, Mock())()
        panel._effective_loading_orientation_map = lambda: {"A": False, "B": True}
        self.assertEqual(panel._manual_orientation_selection(["A", "C"]), {"A": False})
