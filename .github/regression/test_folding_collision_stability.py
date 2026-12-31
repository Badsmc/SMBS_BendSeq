"""Regression of custom mounting and multibend native folded geometry."""
from unittest import TestCase
from math import isclose

from freecad.bendseq.folding_brake import validation as v
from freecad.bendseq.folding_brake.profile import FoldingProfile, FingerStock
from freecad.bendseq.folding_brake.segments import candidates
from freecad.bendseq.folding_brake.kinematics import Pose, bend_length, cycle
from freecad.bendseq.folding_brake.geometry import Geometry, _prism
from freecad.bendseq.folding_brake.tool_library import FingerTool, create_tool
from test_folding_brake import session


class FoldingCollisionStability(TestCase):
    def require_native(self):
        try:
            import FreeCAD, Part
        except ImportError:
            self.skipTest("Native FreeCAD unavailable")

    def test_generic_imported_tool_must_touch_beam(self):
        self.require_native()
        s = session(native=True)
        p = FoldingProfile()
        # Correct overall dimensions, but the upper mounting face is
        # on the wrong side of the beam. A collision-free workpiece
        # cycle is not enough for this detached imported tool.
        shape = _prism(0., 100., ((-45., 0.), (0., 0.), (0., 65.), (-5., 65.)))
        brep = shape.exportBrepToString()
        if isinstance(brep, bytes):
            brep = brep.decode("ascii")
        tool = FingerTool("offset", "Misaligned imported tool", (FingerStock(100, 1),),
                          1., 65., 45., 25., True, brep)
        layout = next(candidates(p, 100., tool=tool))
        args = (s, s.controller.operation_steps, 0, p, layout)
        _, machine = Geometry(*args).at(Pose("CLAMP", 0., 0., p.clamp_opening_mm))
        machine = dict(machine)
        self.assertGreater(machine["finger:1"].distToShape(machine["clamp_beam"])[0], 10.)
        r = v.screen(*args, step_deg=10., seconds=30.)
        self.assertEqual((r.status, r.samples), ("BLOCKED", 1), r)
        self.assertFalse(r.candidate)
        finding = next(f for f in r.findings if f.code == "MOUNTING_LIMIT")
        self.assertEqual(finding.component, "finger:1 / clamp_beam")
        self.assertEqual(finding.pose, Pose("CLAMP", 0., 0., p.clamp_opening_mm))
        fitting = create_tool("Fitting generic tool", (FingerStock(100, 1),))
        layout = next(candidates(p, 100., tool=fitting))
        r = v.screen(*args[:-1], layout, step_deg=10., seconds=30.)
        self.assertEqual(r.status, "UNVERIFIED", r)
        self.assertEqual({f.code for f in r.findings}, {"REFERENCE_GEOMETRY"})

    def test_native_mixed_angle_part_with_cutout_and_formed_flange(self):
        self.require_native()
        from freecad.bendseq.integration.dxf_manual import build_session
        def rect(x, y, w, h):
            points = [(x,y), (x+w,y), (x+w,y+h), (x,y+h), (x,y)]
            return list(zip(points, points[1:]))
        contour = (rect(0,0,100,150) + rect(15,35,12,10) +
                   [((0,30),(100,30)), ((100,75),(0,75)), ((0,120),(100,120))])
        s = build_session("complex", contour, {8:45., 9:-90., 10:120.}, 1., 1.5, .4)
        p = FoldingProfile()
        layouts = {}
        statuses = []
        for i, op in enumerate(s.controller.operation_steps):
            layout = next(candidates(p, bend_length(s, op.bend_id)))
            args = (s, s.controller.operation_steps, i, p, layout)
            g = Geometry(*args, prior_layouts=layouts)
            # Every sample of the optimized checks uses the same native
            # geometry as direct preview, including the passive folds.
            for pose in cycle(g.start, g.target, p.clamp_opening_mm, 10.):
                cached = g.collision_at(pose)
                direct = g.at(pose)
                for fast, exact in zip(cached, direct):
                    self.assertEqual(tuple(n for n, _ in fast),
                                     tuple(n for n, _ in exact))
                    for name, a in fast:
                        b = dict(exact)[name]
                        self.assertTrue(isclose(a.Volume, b.Volume, abs_tol=1e-5), (i, name, pose))
                        for axis in ("XMin", "XMax", "YMin", "YMax", "ZMin", "ZMax"):
                            self.assertAlmostEqual(getattr(a.BoundBox, axis),
                                                   getattr(b.BoundBox, axis), places=5)
            fast = v.screen(*args, seconds=120., step_deg=10., prior_layouts=layouts)
            direct = v.screen(*args, seconds=120., step_deg=10.,
                              prior_layouts=layouts, reuse_static=False)
            self.assertEqual(fast, direct)
            for a, b in zip(fast.findings, direct.findings):
                if a.overlap_bbox_mm is not None:
                    for x, y in zip(a.overlap_bbox_mm, b.overlap_bbox_mm):
                        self.assertAlmostEqual(x, y, places=5)
            statuses.append(fast.status)
            layouts[op.operation_id] = layout
        self.assertEqual(statuses, ["SAMPLED_CLEAR","COLLISION","COLLISION"])
        self.assertTrue(all(angle==0. for angle in s.fold_state.angles.values()))

    def test_interrupted_zone_remains_grouped_with_unverified_reports_and_pdf(self):
        self.require_native()
        import FreeCAD as App
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        from unicodedata import normalize
        import shutil, subprocess
        from freecad.bendseq.integration.dxf_manual import build_session, add_flat_pattern
        from freecad.bendseq.ui.operation_checks import annotate_mesh_geometry, mesh_verdicts, unrepresented_zone_warning
        from freecad.bendseq.ui.pdf_export_options import PdfOptions, sampled_operations_clear
        from freecad.bendseq.folding_brake.labels import details

        def rect(x, y, w, h):
            points = [(x,y), (x+w,y), (x+w,y+h), (x,y+h), (x,y)]
            return list(zip(points, points[1:]))
        contour = rect(0,0,100,140)
        s = build_session("slot", contour + rect(40,65,20,10) +
                          [((0,70),(40,70)), ((60,70),(100,70))],
                          {8:30.,9:30.},1.,1.,.4)
        self.assertEqual(len(s.controller.operation_steps), 1)
        self.assertEqual(s.panel_build.unrepresented_bend_zones, ("B01",))
        p = FoldingProfile()
        layout = next(candidates(p,100.))
        r = v.screen(s,s.controller.operation_steps,0,p,layout,step_deg=10.,seconds=30.)
        self.assertGreater(r.samples,0)
        self.assertEqual(r.status,"UNVERIFIED")
        self.assertEqual({f.code for f in r.findings},{"INTERRUPTED_BEND_GEOMETRY"})
        self.assertIn("B01",details(r))
        l,automatic = v.auto_layout(s,s.controller.operation_steps,0,p,step_deg=10.,seconds=30.)
        self.assertIsNotNone(l)
        self.assertEqual(automatic.status,"UNVERIFIED")
        # A hole elsewhere does not change established normal workflows.
        normal = build_session("normal",contour+rect(40,25,20,10)+[((0,70),(100,70))],
                               {8:30.},1.,1.,.4)
        self.assertEqual(normal.panel_build.unrepresented_bend_zones,())
        self.assertFalse(unrepresented_zone_warning(normal))
        self.assertEqual(v.screen(normal,normal.controller.operation_steps,0,p,layout,
                                  step_deg=10.,seconds=30.).status,"SAMPLED_CLEAR")

        report = dict(completed=["B01"],pending=[],findings=[],conditional_findings=[],unresolved=[])
        annotate_mesh_geometry(report,s)
        checks=mesh_verdicts(report,{})
        self.assertEqual(checks["B01"][0],"warning")
        self.assertIn("B01",checks["B01"][1])
        with patch("freecad.bendseq.ui.pdf_export_options.current_collision_evidence",return_value=True):
            self.assertFalse(sampled_operations_clear(NS(_operation_checks=checks),["B01"]))
        # An independently measured intersection is never removed.
        hit = dict(operation="B01",tool="punch",component="P01",phase="APPROACH")
        report["findings"].append(hit)
        self.assertEqual(mesh_verdicts(report,{})["B01"][0],"collision")
        self.assertEqual(report["findings"],[hit])

        from freecad.bendseq.commands.workspace_runtime import _qt
        core,gui,widgets=_qt()
        app=widgets.QApplication.instance() or widgets.QApplication([])
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        from freecad.bendseq.ui.bend_information import bend_rows
        from freecad.bendseq.ui.bend_instructions_pdf import export_bend_instructions_pdf
        from freecad.bendseq.folding_brake.report import export
        from freecad.bendseq.ui.localization import tr
        with TemporaryDirectory() as folder:
            doc=App.newDocument("Slot")
            try:
                add_flat_pattern(doc,s)
                doc.recompute()
                panel=NS(session=s,tooling_setup=ToolingSetup2D(),backgauge_model=None,
                    _manual_sequence_prefix=(),_bound_smbs_document=lambda:doc,
                    _effective_operation_orientation_map=lambda:{},_rear_frame_for_preview=lambda i:None,
                    _backgauge_preview_position=lambda i:None)
                cnc=Path(folder)/"cnc.pdf";fold=Path(folder)/"fold.pdf"
                export_bend_instructions_pdf(panel,str(cnc),core,gui,bend_rows(panel),options=PdfOptions())
                export(fold,s,s.controller.operation_steps,p,"Generic",{"B01":layout},{"B01":r},PdfOptions(),core,gui)
                for path in (cnc,fold):
                    self.assertTrue(path.read_bytes().startswith(b"%PDF-"))
                    if shutil.which("pdftotext"):
                        text=" ".join(normalize("NFKC",subprocess.check_output(
                            ["pdftotext","-layout",str(path),"-"]).decode()).split())
                        self.assertIn(tr("folding_finding_geometry_unverified"),text)
                        self.assertIn(tr("a_hole_intersects_the_bend_zone",bend="B01"),text)
            finally:App.closeDocument(doc.Name)
