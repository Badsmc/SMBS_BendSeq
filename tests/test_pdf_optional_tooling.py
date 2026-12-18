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

    def test_generate_button_writes_pdf_without_global_pair(self):
        import os
        from freecad.bendseq.commands.pressbrake_2d import _qt
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            _, _, qt = _qt()
        except ImportError:
            self.skipTest("PySide not installed")
        from freecad.bendseq.ui import pdf_export_task as task, bend_instructions_pdf as pdf

        app = qt.QApplication.instance() or qt.QApplication([])
        panel = qt.QWidget()
        panel.timer = NS(isActive=lambda: False)
        panel._task_progress_busy = False
        panel.status = qt.QLabel()
        panel._manual_sequence_prefix = ()
        panel._apply_typed_manual_order = lambda: True
        panel._effective_operation_orientation_map = lambda: {}
        panel._bound_smbs_document = lambda: None
        panel._backgauge_preview_position = panel._rear_frame_for_preview = lambda i: None
        panel.backgauge_model = None
        op = NS(operation_id="B01", bend_id="B01", kind="SINGLE", target_angle_deg=90)
        bend = NS(axis_xyz=((0,0,0),(0,50,0)), bend_zone=NS(outer_radius_mm=2))
        state = NS(transforms={}, bends={"B01": bend}, angles={"B01": 0}, set_angle=lambda *args: None)
        outline = ((-25,0), (25,0), (25,50), (-25,50))
        panel.session = NS(controller=NS(operation_steps=[op], has_stages=False),
                           fold_state=state, panel_vertices_xy={}, graph=None, fixed_panel=None, bend_order=["B01"],
                           part_label="Sheet", local_bend_dimensions_mm={"B01": 25},
                           unfold_data=NS(thickness_mm=1), panel_build=NS(outline_vertices_xy=outline))
        sheet = pdf.PreviewFace3D(tuple((x,y,0) for x,y in outline), "panel_top", "P01")
        prefs = NS(value=lambda key, default, **kw: default, setValue=lambda *a: None)
        tool = NS(name="Selected", tool_id="T1")
        with TemporaryDirectory() as tmp, patch.object(task, "NativePreferences", return_value=prefs), \
                patch.object(task, "set_action_icon"), patch.object(pdf, "FoldState", return_value=state), \
                patch.object(pdf, "compute_machine_pose"), \
                patch.object(pdf, "build_sheet_preview_faces", return_value=(sheet,)), \
                patch.object(pdf, "_operation_faces", return_value=(sheet,)):
            for kind in ("none", "punch", "die"):
                with self.subTest(kind=kind):
                    panel.tooling_setup = ToolingSetup2D(punch=tool if kind == "punch" else None,
                                                        die=tool if kind == "die" else None)
                    task.show_pdf_export_task(panel, lambda w, d, *_: setattr(w, "dialog", d))
                    self.assertFalse(panel.dialog.findChildren(qt.QTabWidget))
                    self.assertFalse(panel.dialog.findChildren(qt.QCheckBox))
                    target = Path(tmp) / (kind + ".pdf")
                    panel.dialog.findChild(qt.QLineEdit).setText(str(target))
                    button = next(b for b in panel.dialog.findChildren(qt.QPushButton)
                                  if b.text() == task.tr("pdf_generate"))
                    button.click()
                    self.assertTrue(target.exists(), panel.status.text())
                    self.assertTrue(target.read_bytes().startswith(b"%PDF-"))
