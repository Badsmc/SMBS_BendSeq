"""Exercise nested workspace methods without starting FreeCAD."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

try:
    from PySide2 import QtCore, QtWidgets
except ImportError:
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        QtWidgets = None


@unittest.skipIf(QtWidgets is None, "requires Qt")
class ManualRows(unittest.TestCase):
    def test_reorder_and_undo(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        source = Path(__file__).resolve().parents[1] / "freecad/bendseq/commands/pressbrake_2d.py"
        names = {"_populate_operations", "_update_operations_visual_state",
                 "_format_operation_row", "_flange_die_warning", "_apply_manual_order_steps",
                 "_operation_tool_button_clicked", "_prebend_button_clicked"}
        tree = ast.parse(source.read_text(encoding="utf-8"))
        methods = [node for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef) and node.name in names]
        scope = dict(QtCore=QtCore, QtWidgets=QtWidgets, _LOADING_ORIENTATION_COLUMN=2,
                     tr=lambda key, **kw: key, set_action_icon=lambda *a, **k: None,
                     reverse_axis_for_operation=lambda *a: False)
        exec(compile(ast.Module(methods, []), str(source), "exec"), scope)
        panel = type("Panel", (QtCore.QObject,), {k: scope[k] for k in names})()
        panel.operations = QtWidgets.QTreeWidget()
        panel.operations.setColumnCount(11)
        panel._closing = panel._staged_dnd_in_progress = False
        panel._manual_selection_enabled = True
        panel._manual_orientation_order = ()
        panel._manual_preview_notice = Mock()
        panel.status = Mock()
        panel._qt_is_valid = panel._playback_alive = lambda *a: True
        for key in ("_manual_orientation_overrides", "_operation_overrides", "_manual_3d_verdicts",
                    "_manual_retract_verdicts", "_conditional_bends_status", "_backgauge_preview_cache"):
            setattr(panel, key, {})
        for key in ("_edit_prebend_dialog", "_edit_operation_tooling", "_sync_manual_order_input",
                    "_update_manual_hint", "_draw_flat_pattern", "_configure_for_active_bend",
                    "_sync_playback_buttons", "_clear_manual_check_feedback"):
            setattr(panel, key, Mock())
        panel.tooling_setup = NS(die=NS(v_opening_mm=12))
        panel._operation_tools = lambda: {}
        ids = ("A", "B", "C")
        session = panel.session = NS(canonical_order=ids, active_bend_index=0,
            local_bend_dimensions_mm=dict(A=4, B=10, C=9),
            fold_state=NS(angles=dict.fromkeys(ids, 0)))
        session.controller = NS(has_stages=False, is_bend_completed=lambda bid: False,
            operation_at=lambda i: NS(operation_id=session.bend_order[i], kind="SINGLE"))

        def reorder(order):
            session.bend_order = order
            session.ordered_bends = [NS(bend_id=b, fixed_panel="X", moving_panel="Y",
                                        angle_deg=90) for b in order]

        session.set_bend_order = reorder
        session.select_bend_index = lambda i: setattr(session, "active_bend_index", i)
        reorder(ids)
        panel._populate_operations()
        row = panel.operations.topLevelItem(0)
        from freecad.bendseq.core.kinematics2d import flange_die_check as flange
        for prefix, first in [(("C",), "C"), (("C","B"), "C"), (("C",), "C"), ((), "A")]:
            with patch.object(flange, "assess_flanges", wraps=flange.assess_flanges) as assess:
                self.assertTrue(panel._apply_manual_order_steps(prefix, lambda stage: None))
                self.assertEqual(assess.call_count, 1)
            self.assertIs(panel.operations.topLevelItem(0), row)
            self.assertEqual("flange_below_die_opening" in row.text(7), first == "A")
            panel.operations.itemWidget(row, 9).click()
            panel.operations.itemWidget(row, 10).click()
            panel._edit_prebend_dialog.assert_called_with(first)
            panel._edit_operation_tooling.assert_called_with(first)
            self.assertEqual(panel._manual_sequence_prefix, list(prefix))
        self.assertEqual(panel._draw_flat_pattern.call_count, 4)
        panel.operations.close()
