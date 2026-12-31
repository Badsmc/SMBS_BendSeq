"""Exercise workspace components without starting FreeCAD."""
import os
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

try:
    from PySide2 import QtCore, QtGui, QtWidgets
except ImportError:
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except ImportError:
        QtWidgets = None


@unittest.skipIf(QtWidgets is None, "requires Qt")
class ManualRows(unittest.TestCase):
    def test_reorder_and_undo(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        from freecad.bendseq.ui.manual_sequence import manual_sequence_mixin
        from freecad.bendseq.ui.flat_pattern import flat_pattern_mixin
        from freecad.bendseq.ui.operation_table import operation_table_mixin

        class Panel(QtWidgets.QWidget, manual_sequence_mixin(QtWidgets, Mock()),
                    flat_pattern_mixin(QtCore, QtGui, QtWidgets),
                    operation_table_mixin(QtCore, QtWidgets, Mock(), 2, QtGui)):
            pass

        panel = Panel()
        panel._flat_view = QtWidgets.QGraphicsView(panel)
        panel._flat_view.update_scene_bounds = Mock()
        panel._create_flat_scene()
        panel._task_progress_busy = False
        panel._manual_sequence_prefix = []
        panel.manual_order_input = QtWidgets.QLineEdit(panel)
        panel.operations = QtWidgets.QTreeWidget()
        panel.operations.setColumnCount(14)
        panel._closing = panel._staged_dnd_in_progress = False
        panel._manual_selection_enabled = True
        panel._manual_orientation_order = ()
        panel._manual_preview_notice = Mock()
        panel.status = Mock()
        panel._qt_is_valid = panel._playback_alive = lambda *a: True
        for key in ("_manual_orientation_overrides", "_operation_overrides", "_manual_3d_verdicts",
                    "_manual_retract_verdicts", "_conditional_bends_status", "_backgauge_preview_cache"):
            setattr(panel, key, {})
        for key in ("_edit_prebend_dialog", "_edit_operation_tooling", "_stop_timer",
                    "_qt_debug_state", "_configure_for_active_bend",
                    "_sync_playback_buttons", "_clear_manual_check_feedback"):
            setattr(panel, key, Mock())
        panel.tooling_setup = NS(punch=NS(name="Fixture punch"), die=NS(v_opening_mm=12, name="Fixture die"))
        panel._operation_tools = lambda: {}
        ids = ("A", "B", "C")
        session = panel.session = NS(canonical_order=ids, active_bend_index=0,
            local_bend_dimensions_mm=dict(A=4, B=10, C=9),
            fold_state=NS(angles=dict.fromkeys(ids, 0)))
        session.can_reorder = lambda: True
        session.reset_all_bends = Mock()
        session.fold_state.bends = dict.fromkeys(ids)
        session.unfold_data = NS(panel_meshes={})
        session.panel_vertices_xy = {}
        session.panel_build = NS(connections=[
            NS(bend_id=b, axis_xy=((i, 0), (i, 10)), angle_deg=90)
            for i, b in enumerate(ids)])
        session.controller = NS(has_stages=False, is_bend_completed=lambda bid: False,
            operation_at=lambda i: NS(operation_id=session.bend_order[i], bend_id=session.bend_order[i], kind="SINGLE"))

        def reorder(order):
            session.bend_order = order
            session.controller.operation_steps = [NS(operation_id=b, bend_id=b) for b in order]
            session.ordered_bends = [NS(bend_id=b, fixed_panel="X", moving_panel="Y",
                                        angle_deg=90) for b in order]

        session.set_bend_order = reorder
        session.select_bend_index = lambda i: setattr(session, "active_bend_index", i)
        reorder(ids)
        translation = patch("freecad.bendseq.ui.operation_table.tr", lambda key, **kw: key)
        translation.start()
        self.addCleanup(translation.stop)
        panel._populate_operations()
        row = panel.operations.topLevelItem(0)
        idle = row.icon(1).cacheKey()
        self.assertFalse(row.icon(1).isNull())
        panel._mesh_collision_identity = "tested"
        panel._check_order = ids
        panel._check_gauge = panel.backgauge_model = None
        panel._operation_checks = {"A": ("collision", "P1"), "B": ("conditional", "P2"), "C": ("clear", "ok")}
        panel._update_operations_visual_state()
        self.assertEqual(len({idle, *(panel.operations.topLevelItem(i).icon(1).cacheKey() for i in range(3))}), 4)
        self.assertIn("P1", row.toolTip(1))
        from freecad.bendseq.core.kinematics2d import flange_die_check as flange
        for prefix, first in [(("C",), "C"), (("C","B"), "C"), (("C",), "C"), ((), "A")]:
            with patch.object(flange, "assess_flanges", wraps=flange.assess_flanges) as assess:
                if len(prefix) > len(panel._manual_sequence_prefix):
                    panel._select_flat_bend(prefix[-1])
                else:
                    panel._undo_manual_bend()
                self.assertEqual(panel._flat_drawn_operation_ids, prefix)
                self.assertEqual(panel.manual_order_input.text(), " ".join(prefix or ids))
                self.assertEqual(assess.call_count, 1)
            self.assertIs(panel.operations.topLevelItem(0), row)
            self.assertEqual(row.icon(1).cacheKey(), idle)
            self.assertEqual("flange_below_die_opening" in row.text(7), first == "A")
            panel.operations.itemWidget(row, 9).click()
            panel.operations.itemWidget(row, 10).click()
            panel._edit_prebend_dialog.assert_called_with(first)
            panel._edit_operation_tooling.assert_called_with(first)
            self.assertEqual(panel._manual_sequence_prefix, list(prefix))
        self.assertEqual(panel._flat_view.update_scene_bounds.call_count, 4)
        previous = panel._flat_render_cache[1]
        panel._select_flat_bend("A")
        self.assertIs(panel._flat_render_cache[1], previous)
        self.assertEqual(previous[0][2].text(), "1")
        self.assertEqual(previous[0][1].data(0), "A")
        # A new part may use the same bend IDs with entirely different axes.
        panel.session = NS(**vars(session))
        panel.session.panel_build = NS(connections=[
            NS(bend_id="A", axis_xy=((45, 0), (45, 20)), angle_deg=90)])
        panel._draw_flat_pattern()
        current = panel._flat_render_cache[1]
        self.assertIsNot(current, previous)
        self.assertEqual(len(panel._flat_scene.items()), 3)
        self.assertEqual(current[0][0].line().x1(), 45)
        panel.operations.close()
        panel.close()


class PartResources(unittest.TestCase):
    def test_release_previous_collision_geometry_and_gauges(self):
        import weakref
        from freecad.bendseq.commands.part_loading import part_loading_mixin
        panel = part_loading_mixin(None, None, None, None)()
        panel.mesh_show_collision_btn = Mock()
        class Shape:
            pass
        shape = Shape()
        old = weakref.ref(shape)
        panel._latest_mesh_collision = (shape,)
        panel._mesh_collision_hits = (shape,)
        panel._collision_preview_tools = {"B02": shape}
        panel._operation_overrides = {"B02": shape}
        panel._auto_plan = (shape,)
        panel._machine_gauge_envelope_cache = (shape,)
        panel._backgauge_preview_cache = {"B02": shape}
        panel._conditional_bends_status = {"B02": "old"}
        panel._flat_render_cache = (shape,)
        del shape
        panel._release_part_results()
        self.assertIsNone(old())
        self.assertFalse(panel._conditional_bends_status)
        self.assertIsNone(panel._mesh_collision_identity)
        panel.mesh_show_collision_btn.hide.assert_called_once()
