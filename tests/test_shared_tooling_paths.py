"""Regression tests for shared tooling and workspace paths."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.commands import press_cycle_controls as cycle
from freecad.bendseq.commands import tool_selection, workspace_commands as commands
from freecad.bendseq.core.kinematics2d import native_tool_loader as loader


class SharedToolingTests(unittest.TestCase):
    def test_explicit_and_virtual_lengths(self):
        for invalid in (False, 0, -1, float("inf"), float("nan"), "100"):
            with self.assertRaises(ValueError):
                loader._length_options("P", invalid, (), (), None)
        with self.assertRaises(ValueError):
            loader._length_options("P", 100, ((-50, 50),), (), None)
        self.assertEqual(loader._length_options("P", 155, (), (), None),
                         (True, (), "ACTIVE_BEND_LENGTH", 155.0))
        self.assertEqual(loader._to_float("NOT_SPECIFIED", "1.5"), 1.5)
        self.assertEqual(loader._to_float(0, 3), 0)

    @unittest.skipUnless(loader.HAS_FREECAD, "requires FreeCAD solids")
    def test_stock_and_offset_geometry(self):
        import Part
        raw = Part.makeBox(8, 15, 100)
        for matrix in (lambda n: loader._matrix_for_die((2, 3), n),
                       lambda n: loader._matrix_for_punch((2, 3), n, 14),
                       lambda n: loader._matrix_for_punch((2, 3), n, 14, reverse_punch=True)):
            base = raw.copy()
            base.transformShape(matrix(100))
            for spans, offsets, bounds, length in (
                ((), (), (-50, 50), 100),
                ((), (-60, 60), (-110, 110), 200),
                (((-100, 0), (0, 100)), (), (-100, 100), 200),
                (((-90, -40), (5, 105)), (), (-90, 105), 150),
            ):
                shape, sections, span, total = loader._assemble_machine_tool(
                    raw, base, "test", 100, spans, offsets, matrix)
                self.assertTrue(shape.isValid())
                self.assertEqual((span, total), (bounds, length))
                self.assertAlmostEqual(shape.Volume, 8 * 15 * length)
                self.assertAlmostEqual(shape.BoundBox.XMin, bounds[0], places=5)
                self.assertAlmostEqual(shape.BoundBox.XMax, bounds[1], places=5)
                self.assertEqual(sum(s.length_mm for s in sections), total)

    def test_tool_selection_and_die_warning(self):
        panel = tool_selection.tool_selection_mixin(None, Mock())()
        panel.session = Mock(active_bend_id="A")
        panel.cycle_config = NS(initial_clearance_mm=3)
        panel.tooling_setup = Mock(tool_assembly=None)
        panel.press_cycle = Mock()
        panel._manual_3d_verdicts = {"A": "old"}
        panel._manual_retract_verdicts = {}
        for name in ("_active_bend_length_mm", "_clear_manual_check_feedback",
                     "_close_tool_assembly_report", "_refresh_tooling_combos", "draw",
                     "_update_tooling_status_label", "_update_operations_visual_state",
                     "_refresh_flange_warning"):
            setattr(panel, name, Mock())
        panel.select_punch("P")
        panel._refresh_flange_warning.assert_not_called()
        panel.select_die("D")
        panel._refresh_flange_warning.assert_called_once_with(notify=True)
        self.assertEqual(panel._manual_3d_verdicts, {})
        self.assertEqual(panel.tooling_setup.align_to_cross_section.call_count, 2)
        panel.tooling_setup.select_die.side_effect = tool_selection.ToolingError("bad die")
        panel.status = Mock()
        panel.select_die("bad")
        panel.status.setText.assert_called_once_with("bad die")
        self.assertEqual(panel.press_cycle.on_tooling_changed.call_count, 2)

    def test_cycle_reuse_keeps_mode_and_updates_tools(self):
        panel = cycle.press_cycle_controls_mixin(None, None, None)()
        panel.session = NS(controller=object())
        panel.press_cycle = panel.backgauge_model = None
        panel.tooling_setup = panel.cycle_config = panel.execution_mode = object()
        panel._rear_frame_for_preview = Mock()
        panel._effective_operation_orientation_map = Mock(return_value={})
        panel._operation_tools = Mock(side_effect=[{}, {"A": "P2"}])
        with patch.object(cycle, "PressCycleController") as create:
            ctrl = create.return_value
            ctrl.sequence = panel.session.controller
            self.assertIs(panel._ensure_press_cycle_controller(), ctrl)
            self.assertIs(panel._ensure_press_cycle_controller(), ctrl)
            create.assert_called_once()
            ctrl.set_execution_mode.assert_called_once_with(panel.execution_mode)
            ctrl.bind_operation_tools.assert_called_with({"A": "P2"})

    def test_commands_reuse_only_an_activated_session(self):
        workspace = NS(session=object(), open_tooling_settings_dialog=Mock(), open_settings_dialog=Mock())
        with patch.object(commands, "get_workspace_widget", side_effect=[None, workspace, workspace]), \
                patch.object(commands.PressBrake2DCommand, "Activated") as simulation:
            commands.ToolingTabCommand().Activated()
            commands.ToolingTabCommand().Activated()
            commands.SettingsCommand().Activated()
            simulation.assert_not_called()
            workspace.open_tooling_settings_dialog.assert_called_once()
            workspace.open_settings_dialog.assert_called_once()

    def test_legacy_user_machine_frame_filename_still_resolves(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from freecad.bendseq.resources.tooling_paths import resolve_machine_frame_fcstd
        with TemporaryDirectory() as folder:
            root = Path(folder)
            legacy = root / "presses" / "cncbender.FCStd"
            legacy.parent.mkdir()
            legacy.touch()
            self.assertEqual(resolve_machine_frame_fcstd(root), legacy)
            current = root / "machine_frame" / "machine_frame.FCStd"
            current.parent.mkdir()
            current.touch()
            self.assertEqual(resolve_machine_frame_fcstd(root), current)
