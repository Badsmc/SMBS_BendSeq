"""Contract tests for the separate folding machine and its shared program."""
from dataclasses import replace
from math import copysign
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
from freecad.bendseq.folding_brake.segments import FingerLayout,validate_layout,candidates
from freecad.bendseq.folding_brake.kinematics import folding_graph,placement,timeline_state,cycle
from freecad.bendseq.folding_brake.program import generate,bound
from freecad.bendseq.bcode import dumps,loads
from freecad.bendseq.bcode.interpreter import apply
from freecad.bendseq.core.kinematics2d.bend_zone import bend_parameters,make_bend_zone
from freecad.bendseq.core.kinematics2d.panel_graph import GraphEdge,PanelGraph
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController


def session(angle=90.,native=False):
    axis=((-50.,0.),(50.,0.))
    zone=make_bend_zone("B01",axis,bend_parameters(copysign(180-abs(angle),angle),
                        1. if angle>0 else 2.5,1.5,.4))
    h=zone.half_width_mm
    panels={"A":((-50.,-80.),(50.,-80.),(50.,-h),(-50.,-h)),
            "B":((-50.,h),(50.,h),(50.,70.),(-50.,70.))}
    graph=PanelGraph(panels,(GraphEdge("B01","B","A",angle,
                                    ((-50.,0.,0.),(50.,0.,0.)),zone),))
    state=FoldState(graph,"A")
    s=NS(graph=graph,fold_state=state,fixed_panel="A",controller=StagedBendSequenceController(state),
         panel_vertices_xy=panels,unfold_data=NS(),part_label="Folding sample",
         local_bend_dimensions_mm={"B01":70.},local_flanges={})
    if native:
        import FreeCAD as App, Part
        faces=[]
        for points in panels.values():
            pts=[App.Vector(x,y,0) for x,y in points]
            faces.append(Part.Face(Part.makePolygon(pts+[pts[0]])))
        s.panel_build=NS(panels=tuple(NS(panel_id=k) for k in panels),panel_faces=tuple(faces),
                          outline_vertices_xy=((-50,-80),(50,-80),(50,70),(-50,70)))
    return s


class Folding(TestCase):
    def test_inventory_and_overhang(self):
        p=FoldingProfile()
        ls=list(candidates(p,100))
        self.assertTrue(ls)
        self.assertEqual(ls[0].lengths_mm,(100.,))
        self.assertEqual(ls[0].span,(-50,50))
        self.assertTrue(any(x.part_x_mm!=0 for x in ls))
        for bad in (FingerLayout((50,50,50),-75,0),FingerLayout((100,),-51,0),
                    FingerLayout((100,),500,550),FingerLayout((25,)*5,-62.5,0)):
            with self.assertRaises(ValueError):validate_layout(p,bad,100)
        self.assertFalse(list(candidates(p,1200)))
        self.assertEqual(FoldingProfile.from_record(p.record()),p)
        with self.assertRaises(ValueError):replace(p,stock=(FingerStock(10,128),FingerStock(20,1)))

    def test_fixed_tangent_negative_and_positive(self):
        for angle in (90.,-90.):
            s=session(angle);p=FoldingProfile()
            for opposite in (False,True):
                layout=next(candidates(p,100,opposite))
                state=timeline_state(s,s.controller.operation_steps,0,layout)
                tf=placement(state,"B01",layout.part_x_mm)
                z=state.bends["B01"].bend_zone
                for a in (0.,angle/2,angle):
                    state.set_angle("B01",a)
                    profile=z.section_profile(a)
                    self.assertAlmostEqual(profile["neutral_length"],z.bend_allowance_mm)
                    self.assertAlmostEqual(profile["outer"][0][0],-z.half_width_mm)
                    self.assertAlmostEqual(profile["outer"][0][1],-1.5 if angle>0 else 0.)
                    point=state.transforms[state.bends["B01"].moving_panel].point(
                        (0.,(1. if state.bends["B01"].moving_left else -1.)*z.half_width_mm,
                         -z.k_factor_ansi*z.thickness_mm if angle>0 else -z.thickness_mm+z.k_factor_ansi*z.thickness_mm))
                    self.assertAlmostEqual(tf.apply(point)[2],
                         (1-z.k_factor_ansi)*z.thickness_mm
                         +z.neutral_radius_mm*(1-__import__("math").cos(__import__("math").radians(a)))
                         + (z.bend_allowance_mm-z.neutral_radius_mm*abs(__import__("math").radians(a)))*abs(__import__("math").sin(__import__("math").radians(a))),places=7)
                self.assertEqual(s.fold_state.angles["B01"],0.)

    def test_prebend_cumulative_cycle(self):
        s=session(-90.);s.controller.add_prebend("B01",-30.,append=True)
        layout=next(candidates(FoldingProfile(),100))
        st=timeline_state(s,s.controller.operation_steps,1,layout)
        self.assertEqual(st.angles["B01"],-30.)
        poses=cycle(-30,-90,40)
        self.assertTrue(any(p.phase=="PICKUP" for p in poses))
        self.assertEqual(poses[-1].angle_deg,-90)
        self.assertEqual(poses[-1].leaf_angle_deg,0)
        self.assertEqual(poses[-1].clamp_lift_mm,40)
        self.assertTrue(all(p.leaf_angle_deg>=0 for p in poses))

    def test_bcode_and_common_geometry(self):
        s=session();p=FoldingProfile();layout=next(candidates(p,100))
        program=generate(s,"Manual",p,{"B01":layout})
        portable=loads(dumps(program))
        self.assertEqual(bound(s,portable),(p,{"B01":layout}))
        with self.assertRaises(ValueError):apply(NS(),portable)
        with self.assertRaises(ValueError):bound(session(-90.),portable)
        with self.assertRaises(ValueError):
            dumps(replace(program,operations=(replace(program.operations[0],punch="P",die="D"),)))
        s.controller.add_prebend("B01",30.,append=True)
        with self.assertRaises(ValueError):bound(s,portable)

    def test_independent_catalogues_and_legacy_migration(self):
        import json
        from freecad.bendseq.commands.machine_profile_catalog import Catalogue,capture
        from test_machine_profile_catalog import Profiles
        m=Profiles();m.setUp()
        try:
            with TemporaryDirectory() as folder:
                path=Path(folder)/"profiles.json"
                press=Catalogue(path);manual=Catalogue(path,folding=True)
                raw=capture(m.panel);folding=FoldingProfile().record()
                press.save("Press",raw)
                before=path.read_bytes()
                manual.save("Folder",folding)
                self.assertEqual(path.read_bytes(),before)
                self.assertEqual(press.read(),{"Press":raw})
                self.assertEqual(manual.read(),{"Folder":folding})
                with self.assertRaises(ValueError):press.save("Wrong",folding)
                with self.assertRaises(ValueError):manual.save("Wrong",raw)
                # Mixed legacy file with an already copied manual record:
                # interrupted migration must be safe and idempotent.
                path.write_text(json.dumps({"version":1,"profiles":{"Press":raw,"Folder":folding,"Second":folding}}))
                self.assertEqual(manual.read(),{"Folder":folding,"Second":folding})
                self.assertEqual(json.loads(path.read_text())["profiles"],{"Press":raw})
                self.assertEqual(press.read(),{"Press":raw})
                # An unrelated corrupt file does not disable the other mode.
                good=manual.path.read_bytes()
                manual.path.write_text("bad")
                self.assertEqual(press.read(),{"Press":raw})
                manual.path.write_bytes(good)
                path.write_text("bad")
                self.assertEqual(manual.read(),{"Folder":folding,"Second":folding})
                self.assertEqual(path.read_text(),"bad")
        finally:m.doCleanups()

    def test_migration_conflict_never_overwrites_either_file(self):
        import json
        from freecad.bendseq.commands.machine_profile_catalog import Catalogue
        with TemporaryDirectory() as folder:
            path=Path(folder)/"profiles.json"
            manual=Catalogue(path,folding=True)
            original=FoldingProfile().record()
            manual.save("Folder",original)
            other=replace(FoldingProfile(),clamp_opening_mm=50.).record()
            path.write_text(json.dumps({"version":1,"profiles":{"Folder":other}}))
            previous=(path.read_bytes(),manual.path.read_bytes())
            with self.assertRaises(ValueError):manual.read()
            self.assertEqual((path.read_bytes(),manual.path.read_bytes()),previous)

    def test_fractional_segment_lengths_are_not_rounded_away(self):
        from freecad.bendseq.folding_brake.segments import combinations,_combinations
        p=FoldingProfile(end_overhang_mm=0.,stock=(FingerStock(50.001,1),FingerStock(25.0015,2)))
        self.assertEqual(combinations(p,50.003),((25.0015,25.0015),))
        row=next(candidates(p,50.003))
        self.assertEqual(validate_layout(p,row,50.003),row)
        before=_combinations.cache_info().hits
        self.assertEqual(combinations(p,50.003),((25.0015,25.0015),))
        self.assertEqual(_combinations.cache_info().hits,before+1)
        self.assertEqual(combinations(replace(p,stock=(FingerStock(50.001,1),)),50.003),())

    def test_native_clearance_and_embedded_storage(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from freecad.bendseq.folding_brake.validation import screen
        from freecad.bendseq.folding_brake.storage import stage,read
        s=session(native=True);p=FoldingProfile();layout=next(candidates(p,100))
        report=screen(s,s.controller.operation_steps,0,p,layout,seconds=30.,step_deg=10.)
        self.assertEqual(report.status,"SAMPLED_CLEAR",repr(report))
        collision=screen(s,s.controller.operation_steps,0,replace(p,pivot_z_mm=0.),layout,seconds=30.,step_deg=10.)
        self.assertEqual(collision.status,"COLLISION",repr(collision))
        self.assertTrue(collision.findings[-1].volume_mm3>0.)
        unknown=screen(s,s.controller.operation_steps,0,p,replace(layout,virtual=True),seconds=30.,step_deg=10.)
        self.assertEqual(unknown.status,"UNVERIFIED")
        self.assertIn("VIRTUAL_TOOLING",{f.code for f in unknown.findings})
        doc=App.newDocument("FoldTest")
        try:
            obj=doc.addObject("Part::Feature","Unfold")
            program=generate(s,"Manual",p,{"B01":layout})
            stage(obj,s,program)
            self.assertEqual(dumps(read(obj,s)),dumps(program))
            with TemporaryDirectory() as folder:
                path=str(Path(folder)/"test.FCStd");doc.saveAs(path)
                App.closeDocument(doc.Name);doc=App.openDocument(path)
                self.assertEqual(dumps(read(doc.getObject("Unfold"),s)),dumps(program))
        finally:
            App.closeDocument(doc.Name)

    def test_partial_bend_side_dependency_and_rebase(self):
        from freecad.bendseq.folding_brake.validation import limits
        from freecad.bendseq.folding_brake.program import rebase
        s=session();p=FoldingProfile();layout=next(candidates(p,100))
        old=generate(s,"Manual",p,{"B01":layout})
        s.controller.add_prebend("B01",30.,append=True)
        a,b=s.controller.operation_steps
        recovered=rebase(s,loads(dumps(old)))
        self.assertEqual(len(recovered.operations),2)
        self.assertNotIn("folding_layout",recovered.operations[-1].setup)
        first={a.operation_id:layout}
        st=timeline_state(s,s.controller.operation_steps,1,replace(layout,opposite=True),prior_layouts=first)
        self.assertTrue(st.bends["B01"].bend_zone.leading_rest)
        f=limits(s,s.controller.operation_steps,1,p,replace(layout,opposite=True),prior_layouts=first)
        self.assertIn("PREBEND_SIDE",{r.code for r in f})
        f=limits(s,s.controller.operation_steps,1,p,layout)
        self.assertIn("PREBEND_UNVERIFIED",{r.code for r in f})

    def test_cancellation_and_timeout_do_not_claim_clear(self):
        from freecad.bendseq.folding_brake.validation import screen
        s=session();p=FoldingProfile();layout=next(candidates(p,100))
        self.assertEqual(screen(s,s.controller.operation_steps,0,p,layout,
                                cancelled=lambda:True).status,"CANCELLED")
        self.assertEqual(screen(s,s.controller.operation_steps,0,p,layout,
                                deadline=0.).status,"TIME_LIMIT")

    def test_localization_and_status_keys(self):
        from freecad.bendseq.ui.localization import tr,_catalog,_SUPPORTED
        from dataclasses import fields
        keys={"folding_field_"+f.name for f in fields(FoldingProfile) if f.name not in {"visual_model","geometry_estimated"}}
        keys|={"folding_status_"+s.lower() for s in ("UNCHECKED","SAMPLED_CLEAR","UNVERIFIED","BLOCKED","COLLISION","TIME_LIMIT","CANCELLED")}
        for lang in _SUPPORTED:
            self.assertTrue(keys<=set(_catalog(lang)))
            for key in keys:
                self.assertNotEqual(tr(key,language=lang),key)

    def test_native_pdf(self):
        try:
            import FreeCAD as App,Part
            from freecad.bendseq.commands.workspace_runtime import _qt
            core,gui,qt=_qt()
        except ImportError:self.skipTest("Native FreeCAD Qt unavailable")
        if qt.QApplication.instance() is None:self.skipTest("Qt host unavailable")
        from freecad.bendseq.folding_brake.report import export
        from freecad.bendseq.folding_brake.validation import Report
        from freecad.bendseq.ui.pdf_export_options import PdfOptions
        s=session(native=True)
        with TemporaryDirectory() as folder:
            p=FoldingProfile();layout=next(candidates(p,100));target=Path(folder)/"manual.pdf"
            export(target,s,s.controller.operation_steps,p,"Example",{"B01":layout},
                   {"B01":Report("SAMPLED_CLEAR",samples=29)},PdfOptions(),core,gui)
            self.assertTrue(target.read_bytes().startswith(b"%PDF-"))
            self.assertGreater(target.stat().st_size,5000)
