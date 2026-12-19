"""Integration check for DXF input, native shape persistence and operator PDF."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


class DxfPdfWorkflow(unittest.TestCase):
    def test_native_export(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            import FreeCAD as App
            import Part
            from freecad.bendseq.commands.pressbrake_2d import _qt
            core, gui, widgets = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        from types import SimpleNamespace
        from freecad.bendseq.integration.dxf_manual import read_lines, build_session, add_flat_pattern
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        from freecad.bendseq.core.kinematics2d.gauge_preview import sequenced_gauge_envelopes
        from freecad.bendseq.core.kinematics2d.loading_orientation_preview import plan_preview_loading_orientations
        from freecad.bendseq.ui.bend_information import bend_rows
        from freecad.bendseq.ui.bend_instructions_pdf import export_bend_instructions_pdf

        app = widgets.QApplication.instance() or widgets.QApplication([])
        outline = [(0, 0), (90, 0), (90, 100), (0, 100), (0, 0)]
        lines = list(zip(outline, outline[1:])) + [((10, 0), (10, 100)), ((33, 0), (33, 100))]
        data = "0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n"
        for (x,y), (u,v) in lines:
            data += f"0\nLINE\n8\n0\n10\n{x}\n20\n{y}\n11\n{u}\n21\n{v}\n"
        with TemporaryDirectory() as tmp:
            dxf = Path(tmp) / "probe.dxf"
            native = dxf.with_suffix(".FCStd")
            pdf = dxf.with_suffix(".pdf")
            for hole in (False, True):
                circle = "0\nCIRCLE\n8\n0\n10\n67\n20\n50\n40\n5\n" if hole else ""
                dxf.write_text(data + circle + "0\nENDSEC\n0\nEOF\n", encoding="ascii")
                session = build_session(dxf, read_lines(dxf), {4:90., 5:-65.}, 1.5, 1., .31)
                self.assertAlmostEqual(session.local_bend_dimensions_mm["B01"], 10.)
                self.assertAlmostEqual(session.local_bend_dimensions_mm["B02"], 23.)
            doc = App.newDocument("DxfTest")
            try:
                add_flat_pattern(doc, session)
                doc.recompute()
                doc.saveAs(str(native))
            finally:
                App.closeDocument(doc.Name)
            doc = App.openDocument(str(native))
            try:
                self.assertEqual(len(doc.DXFContours.Shape.Wires), 2)
                self.assertEqual(len(doc.DXFBendLines.Shape.Edges), 2)
                plans = plan_preview_loading_orientations(session.fold_state, session.panel_vertices_xy,
                                                          session.bend_order, centered_finger_count=2)
                reverse = {p.bend_id:p.reverse_axis for p in plans}
                stops, errors = sequenced_gauge_envelopes(session, finger_count=2, reverse_axis_by_bend=reverse)
                self.assertFalse(errors)
                panel = SimpleNamespace(session=session, tooling_setup=ToolingSetup2D(), backgauge_model=None,
                                        _manual_sequence_prefix=(), _bound_smbs_document=lambda:doc,
                                        _effective_operation_orientation_map=lambda:reverse,
                                        _rear_frame_for_preview=lambda i:None, _backgauge_preview_position=lambda i:None)
                from freecad.bendseq.core.kinematics2d.punch_orientation import oriented_punch
                profile = SimpleNamespace(name="Probe", tool_id="Probe", punch_reversed=False)
                for reversed_mount in (None, False, True):
                    if reversed_mount is not None:
                        panel.tooling_setup = ToolingSetup2D(punch=oriented_punch(profile, reversed_mount))
                    export_bend_instructions_pdf(panel, str(pdf), core, gui, bend_rows(panel))
                    self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
                    self.assertFalse(any(session.fold_state.angles.values()))
                    if shutil.which("pdftotext"):
                        text = subprocess.check_output(["pdftotext", "-layout", str(pdf), "-"]).decode()
                        for value in ("11.35", "25.11", "10.00", "23.00"):
                            self.assertIn(value, text)
                        for _, hits in stops.values():
                            self.assertIn(f"S = {hits[0][0]:.2f}", text)
                        if reversed_mount:
                            self.assertIn("180°", text.split("\f")[0])
                ctrl = session.controller
                ctrl.add_prebend("B01", 30.)
                ctrl.add_prebend("B01", 60., append=True)
                ctrl.reorder_operations(("B01.1", "B02", "B01.2", "B01.3"))
                reverse.update({"B01.1": True, "B01.2": False, "B01.3": True})
                export_bend_instructions_pdf(panel, str(pdf), core, gui, bend_rows(panel))
                self.assertFalse(any(session.fold_state.angles.values()))
                if shutil.which("pdftotext"):
                    pages = subprocess.check_output(["pdftotext", "-layout", str(pdf), "-"]).decode().split("\f")
                    for i, ids in enumerate((("B01.1", "B02"), ("B01.2", "B01.3")), 1):
                        for oid in ids:
                            self.assertIn(oid, pages[i])
                    for angle in ("+30.00°", "+60.00°", "+90.00°"):
                        self.assertIn(angle, pages[2])
            finally:
                App.closeDocument(doc.Name)
