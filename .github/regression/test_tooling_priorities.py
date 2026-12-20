"""Check production choices and the active plan's five-step controls."""
import os
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless

import test_production_tooling as production
from test_shifted_stock import usable

from freecad.bendseq.commands.tooling_rank import Trial, best_path, _segment_actions
from freecad.bendseq.core.kinematics2d.operation_cost import OperationWeights
from freecad.bendseq.ui.tooling_priorities import DEFAULTS, GROUPS, adjusted, level, priorities_dialog


def settings(**overrides):
    values = {key: 3 for _, rows in GROUPS for key, fields in rows}
    return dict(values, **overrides)


class Priorities(TestCase):
    def setUp(self):
        self.fx = production.ProductionTools()
        self.fx.setUp()
        self.fx.steps = self.fx.steps[:2]

    def test_one_click_changes_the_winner_without_touching_a_pin_or_allowing_a_hit(self):
        f = self.fx
        f.tools.append(NS(**dict(vars(f.p), tool_id="P2")))

        def screen(session, cycle, ops, operation_tools, **kw):
            op, = ops
            candidate = operation_tools[op]
            if op == "B" and candidate.punch.tool_id == "P" and candidate.die.tool_id == "D1":
                return usable([{"tool": "punch"}])
            return usable()

        for n, pair, expected in [(3, ("P2", "D1"), 80), (4, ("P", "D2"), 100)]:
            weights = OperationWeights(**adjusted(DEFAULTS, settings(priority_punch=n)))
            metrics = {}
            plan, blocked, errors = f.run_plan(screen, pinned={"A": f.setup}, metrics=metrics, weights=weights)
            self.assertFalse(blocked or errors)
            self.assertIs(plan["A"], f.setup)
            self.assertEqual((plan["B"].punch.tool_id, plan["B"].die.tool_id), pair)
            self.assertEqual(metrics["tool_changes"], 1)
            self.assertAlmostEqual(metrics["penalty"], expected)
            self.assertAlmostEqual(sum(metrics["penalties"]["B"].values()), expected)

    def test_scales_roundtrip_and_untouched_legacy_values(self):
        self.assertEqual(len(settings()), 11)
        for _, rows in GROUPS:
            for key, fields in rows:
                for n in range(1, 6):
                    values = adjusted(DEFAULTS, settings(**{key:n}))
                    self.assertEqual(level(values, fields[0]), n)
                    self.assertEqual(OperationWeights(**values).to_dict(), values)
                    for name in fields:
                        self.assertEqual(values[name], DEFAULTS[name] * 2**(n-3))
        legacy = dict(DEFAULTS, flip=7.8, shift_deadband_mm=.27)
        self.assertEqual(adjusted(legacy, settings(priority_punch=5))["flip"], 7.8)
        self.assertEqual(adjusted(legacy, settings(), reset=True), dict(DEFAULTS, shift_deadband_mm=.27))

    def test_signed_gauge_transfer_and_real_sheet_motion(self):
        trial = Trial(self.fx.setup, rotations=(production.TURN, production.I), gauge=(0,0,20,-5))
        other = replace(trial, rotations=(production.FLIP, production.I), gauge=(0,0,20,5), reaches=(10,110))
        totals = {}
        weights = OperationWeights(**adjusted(DEFAULTS, settings(priority_height=2, priority_flip=4)))
        best_path(self.fx.steps, {"A":[trial], "B":[other]}, weights=weights, totals=totals)
        self.assertEqual(totals["penalties"]["B"], {"flip":16., "gauge_z":7., "operator_side":13.})

    def test_station_shift_is_not_charged_as_segment_moves(self):
        parts = ((25, "", 0), (25, "", 0))
        first = replace(self.fx.setup, virtual_segments=(parts, parts), station_xm_mm=-100)
        second = replace(first, station_xm_mm=100)
        totals = {}
        best_path(self.fx.steps, {"A":[Trial(first)], "B":[Trial(second)]}, totals=totals)
        self.assertEqual(totals["penalties"]["B"], {"shift":21.})
        self.assertEqual(_segment_actions({(0,20,0,0)}, {(20,40,0,0)}), (0,1))
        self.assertEqual(_segment_actions({(0,20,5,0)}, {(20,40,0,5)}), (2,0))

    @skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "requires offscreen Qt")
    def test_dialog_apply_reset_cancel(self):
        try:
            import FreeCAD, FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD unavailable")
        from freecad.bendseq.commands.workspace_runtime import _qt
        core, _, qt = _qt()
        app = qt.QApplication.instance() or qt.QApplication([])
        panel = qt.QWidget()
        panel.session = object()
        panel.status = qt.QLabel()
        panel._operation_weights = DEFAULTS.copy()
        panel._task_progress_busy = False
        for apply, expected in [(True,160.), (False,160.), (True,80.)]:
            dialog = priorities_dialog(panel, core, qt)
            dialog.resize(300, dialog.sizeHint().height())
            dialog.show()
            app.processEvents()
            self.assertEqual(len(dialog.findChildren(qt.QSlider)), 11)
            slider = dialog.findChild(qt.QSlider, "SMBS_priority_punch")
            self.assertEqual((slider.minimum(), slider.maximum(), slider.singleStep()), (1,5,1))
            reset, cancel, save = dialog.findChildren(qt.QPushButton)
            if slider.value() == 3:
                dialog.findChildren(qt.QToolButton)[1].click()
                self.assertEqual(slider.value(), 4)
            else:
                reset.click()
                self.assertEqual(slider.value(), 3)
            (save if apply else cancel).click()
            self.assertEqual(panel._operation_weights["punch_change"], expected)
            dialog.deleteLater()
        panel.deleteLater()
