"""Incomplete tool selections must not trigger assembly planning or ram placement."""
from types import SimpleNamespace as NS
from unittest import TestCase

from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.ui.bend_information import bend_rows
from freecad.bendseq.ui.bend_instructions_pdf import _has_pair, _tool_line


class OptionalToolingTest(TestCase):
    def test_incomplete_pairs_need_no_inventory_or_clamp_configuration(self):
        step = NS(operation_id="B01", bend_id="B01", kind="SINGLE", target_angle_deg=90)
        session = NS(controller=NS(operation_steps=[step], has_stages=False),
                     fold_state=NS(bends={"B01": NS()}), local_bend_dimensions_mm={"B01": 25})
        tool = NS(name="Selected", tool_id="T1")
        for punch, die in ((None, None), (tool, None), (None, tool)):
            with self.subTest(punch=punch, die=die):
                setup = ToolingSetup2D(punch=punch, die=die)
                workspace = NS(session=session, tooling_setup=setup, _backgauge_preview_position=lambda i: None)
                row, = bend_rows(workspace)
                self.assertFalse(_has_pair(setup))
                self.assertEqual(row[4:7], ("—", "25.00", "+90.00"))
                for kind, selected, text in zip(("punch", "die"), (punch, die), row[-2:]):
                    self.assertEqual(_tool_line(setup, kind, text), "Selected (T1)" if selected else "—")
        self.assertTrue(_has_pair(ToolingSetup2D(punch=tool, die=tool)))
