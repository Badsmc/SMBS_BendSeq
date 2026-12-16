"""Workspace tooling contracts without a running FreeCAD application."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.commands.mesh_review import mesh_review_mixin
from freecad.bendseq.commands.tool_assembly_dialog import tool_assembly_mixin
from freecad.bendseq.commands.tool_selection import tool_selection_mixin, ToolKind, ValidationStatus


class Workspace(tool_selection_mixin(None, Mock()),
                tool_assembly_mixin(None, Mock(), Mock()),
                mesh_review_mixin(None, None, None, Mock(), Mock(), Mock())):
    pass


class ToolingControls(unittest.TestCase):
    def setUp(self):
        self.panel = Workspace()
        self.panel.session = NS(bend_order=("A", "B"), active_bend_id="B",
                                fold_state=NS(bends={"B": NS(axis_xyz=((0,0,0), (3,4,0)))}))
        self.panel._manual_sequence_prefix = []

    def test_selection_preserves_existing_die(self):
        panel = self.panel
        panel.tooling_setup = Mock(punch=None, die=object())
        panel._update_tooling_status_label = Mock()
        valid = NS(tool_id="P2", kind=ToolKind.PUNCH, validation_status=ValidationStatus.GEOMETRY_VERIFIED)
        invalid = NS(tool_id="P1", kind=ToolKind.PUNCH, validation_status=ValidationStatus.INVALID)
        panel.tool_library = Mock()
        panel.tool_library.list_tools.return_value = [valid, invalid]
        panel._auto_select_default_tooling()
        panel.tooling_setup.select_punch.assert_called_once_with(valid)
        panel.tooling_setup.select_die.assert_not_called()

    def test_assembly_and_plan_follow_manual_prefix(self):
        panel = self.panel
        self.assertEqual(panel._active_bend_length_mm(), 5)
        self.assertEqual(panel._tool_assembly_order(), ("A", "B"))
        panel._mesh_preview_identity = lambda: "pose"
        panel._operation_overrides = {"A": "manual"}
        panel._auto_plan = (panel._tool_plan_key(), {"A": "auto", "B": "tool"}, {"B": "preview"})
        self.assertEqual(panel._operation_tools(), {"A": "manual", "B": "tool"})
        self.assertEqual(panel._operation_tools(playback=True)["B"], "preview")
        panel._manual_sequence_prefix.append("B")
        self.assertEqual(panel._tool_assembly_order(), ("B",))
        self.assertEqual(panel._operation_tools(), {"A": "manual"})
        self.assertIsNone(panel._auto_plan)

    def test_stale_mesh_is_hidden(self):
        panel = self.panel
        panel._mesh_collision_identity = "old"
        panel._mesh_preview_identity = lambda: "new"
        panel.mesh_show_collision_btn = Mock()
        panel.status = Mock()
        panel._open_coin_preview = Mock()
        panel._show_next_mesh_collision()
        panel.mesh_show_collision_btn.hide.assert_called_once()
        panel._open_coin_preview.assert_not_called()

    def test_disabled_fast_exits_before_freecad_import(self):
        from freecad.bendseq.commands import fast_sequence_dialog as fast
        with patch.object(fast, "is_fast_search_enabled", return_value=False):
            fast.run_search(self.panel, None, None, None, None)
