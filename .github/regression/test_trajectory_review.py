"""Numerical schedule and real OCC trajectory regressions."""
from math import cos, radians, sin
from unittest import TestCase

from freecad.bendseq.core.kinematics2d.trajectory_sampling import Sampling, stride
from freecad.bendseq.folding_brake.kinematics import cycle, refined_cycle
from freecad.bendseq.commands.transfer_review import Frame, PlacementTransform3D, Passage, traverse, probe
from freecad.bendseq.commands.path_review import Result


class Schedule(TestCase):
    def test_baseline_and_order(self):
        for mode in ("quick","adaptive","extended","diagnostic"):
            s = Sampling(mode)
            s.radius,s.gap = 300.,.1
            points = list(s.press(-90,0))
            self.assertEqual(points,sorted(set(points)))
            self.assertTrue({0,.25,.5,.75,1}.issubset(points))
            if mode=="quick":
                self.assertEqual(len(points),5)
            else:
                self.assertTrue(any(12.<90*t<13. for t in points))
            base = cycle(-35.,-90.,46.,5.)
            poses = list(refined_cycle(base,s))
            self.assertEqual([p for p in poses if p in base],list(base))
            self.assertEqual((poses[0],poses[-1]),(base[0],base[-1]))
            self.assertTrue(all(-90<=p.angle_deg<=-35 for p in poses))

    def test_serialized_path_hits_and_open_intervals_reach_verdict(self):
        import json
        from types import SimpleNamespace as NS
        from freecad.bendseq.commands.transfer_review import Witness
        from freecad.bendseq.core.kinematics2d.trajectory_sampling import collect_paths
        from freecad.bendseq.ui.operation_checks import mesh_verdicts
        hit = Result("extended")
        hit.add(Witness("OUT",.5,"A","punch",0.,(),NS(Volume=1.5),object(),object()))
        hit.add(Witness("OUT",.6,"A","clamps",0.,(),NS(Volume=.4),object(),object()))
        hit.add(Witness("OUT",.7,"A","clamps",0.,(),NS(Volume=.1),object(),object()))
        self.assertEqual(len(hit.witnesses),1)
        paths = {"B01":hit,"B02":Result("extended",open_intervals=2),"B03":Result("extended")}
        report = dict(completed=list(paths),pending=[],findings=[],unresolved=[],conditional_findings=[])
        report["trajectory"] = collect_paths(paths,report["completed"],report["findings"],report["unresolved"])
        checks = mesh_verdicts(json.loads(json.dumps(report)),{})
        self.assertEqual([checks[k][0] for k in paths],["collision","warning","clear"])
        self.assertEqual([(h["tool"],h["occ_overlap_volume_mm3"]) for h in report["findings"]],
                         [("punch",1.5),("clamps",.4)])

    def test_distance_feedback_and_bad_input(self):
        far = stride("adaptive",22.5,0,300,1000.)
        near = stride("adaptive",22.5,0,300,.01)
        self.assertGreater(far,near)
        self.assertGreater(near,stride("diagnostic",22.5,0,300,.01))
        with self.assertRaises(ValueError):
            stride("extended",float("nan"),0,2.,0)
        with self.assertRaises(ValueError):
            Sampling("unknown")


class NativePath(TestCase):
    def setUp(self):
        try:
            import FreeCAD,Part
        except ImportError:
            self.skipTest("Native OCC required")
        self.A,self.P=FreeCAD,Part
        self.tf=PlacementTransform3D(((1,0,0),(0,1,0),(0,0,1)),(0,0,0))

    def test_narrow_post_between_original_angles(self):
        A,P=self.A,self.P
        post=P.makeCylinder(2,30,A.Vector(290*cos(radians(12.5)),290*sin(radians(12.5)),-5))
        plate=P.makeBox(300,1.5,20,A.Vector(0,-.75,0))
        def hit(angle):
            moved=plate.copy()
            moved.rotate(A.Vector(),A.Vector(0,0,1),angle)
            return probe(moved,post,"BENDING",angle/90,"sheet","post",angle=angle)
        self.assertFalse(any(hit(x).common is not None for x in (*range(0,91,5),22.5,67.5)))
        s=Sampling("adaptive")
        s.radius=300.
        count=0
        for t in s.press(90.,0.):
            row=hit(t*90)
            count+=1
            if row.common is not None:
                break
            s.gap=row.gap
        self.assertIsNotNone(row.common)
        self.assertAlmostEqual(row.angle,12.5,delta=.55)
        self.assertLess(count,20)

    def test_containment_and_empty_gap(self):
        a,b=self.P.makeBox(10,10,10),self.P.makeBox(1,1,1,self.A.Vector(2,2,2))
        row=probe(a,b,"FOLD",.5,"A","B")
        self.assertAlmostEqual(row.common.Volume,1.)
        self.assertEqual(row.gap,0.)
        result=Result("extended")
        result.add(row)
        self.assertTrue(result.hit)

    def test_thin_barrier_and_far_sweep(self):
        A,P=self.A,self.P
        part=P.makeBox(2,.05,1)
        def run(x):
            post=P.makeBox(1,.05,4,A.Vector(x,3.14159,-1))
            start=Frame((("S",part),),(("thin",post),),self.tf)
            result=Passage()
            for _ in traverse(start,None,0.,result):
                pass
            return result
        crossed,far=run(.5),run(100.)
        self.assertTrue(any(r.common is not None and r.phase=="OUT" for r in crossed.rows))
        self.assertEqual(far.unresolved,0)
        self.assertEqual(far.count,6)
        self.assertLess(far.count,crossed.count)
        self.assertAlmostEqual(part.BoundBox.YMin,0.)

    def test_no_proof_for_near_contact_at_limit(self):
        part=self.P.makeBox(2,2,2)
        tool=self.P.makeCylinder(1,3,self.A.Vector(2.7,2.72,0))
        result=Passage()
        for _ in traverse(Frame((("S",part),),(("T",tool),),self.tf),None,1.,result,resolution=100):
            pass
        self.assertGreater(result.unresolved,0)

    def test_folding_refined_oracle(self):
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.validation import screen
        from freecad.bendseq.folding_brake.profile import FoldingProfile
        from freecad.bendseq.folding_brake.segments import candidates
        s=session(30.,native=True)
        p=FoldingProfile()
        layout=next(candidates(p,100))
        trace=[]
        report=screen(s,s.controller.operation_steps,0,p,layout,mode="adaptive",trace=trace,seconds=40)
        self.assertIn(report.status,("SAMPLED_CLEAR","UNVERIFIED"),report)
        self.assertEqual(report.poses,tuple(trace))
        self.assertGreater(report.samples,len(cycle(0.,30.,p.clamp_opening_mm)))

    def test_motion_of_gauge_between_operations(self):
        from types import SimpleNamespace as NS
        from freecad.bendseq.commands.path_review import gauge_path
        A,P=self.A,self.P
        die=P.makeBox(1,1,1,A.Vector(4.,0.,0.))
        sheet=P.makeBox(1,1,1,A.Vector(0,40.,0.))
        def frame(x):
            finger=P.makeBox(2,2,2,A.Vector(x,0.,0.))
            return Frame((("S",sheet),),(("die",die),("gauge:1",finger)),self.tf)
        panel=NS(press_cycle=NS(animate_workpiece_transfer=True),
                 backgauge_model=NS(z_min_mm=-1.,z_max_mm=20.),
                 _coin_backgauge_positions=lambda i,**kw:((i*9.,),(0.,0.),""),
                 _gauge_limit_geometry=lambda *a:((0.,2.,0.,2.,0.,2.),(0.,2.),(),()),
                 _limit_gauge_height=lambda index,position,*a,**kw:(position,""))
        result=Result("extended")
        list(gauge_path(panel,0,None,None,frame(0.),frame(9.),result,1e-4))
        self.assertTrue(result.hit)
        self.assertEqual(result.worst.phase,"Backgauge")
        self.assertTrue(0<result.worst.fraction<1)

    def test_missing_cad_does_not_disappear(self):
        from types import SimpleNamespace as NS
        from freecad.bendseq.commands.path_review import PressReview
        obj=PressReview(NS(),"extended",1.,1e-4)
        obj.begin(0,"B01",None,{})
        self.assertGreaterEqual(len(obj.results["B01"].warnings),3)

    def test_real_brake_assembly_uses_viewer_axes(self):
        from pathlib import Path
        from freecad.bendseq.commands.path_review import mounted_frame
        from freecad.bendseq.ui.coin3d_machine import load_frame_meshes
        try:
            import AssemblyApp
        except ImportError:
            self.skipTest("Assembly unavailable")
        root=next(p for p in Path(__file__).resolve().parents if (p/"package.xml").is_file())
        root=root/"freecad/bendseq/resources/default_toollibrary"
        shapes=dict(mounted_frame(root))
        frame,beam,_,_=load_frame_meshes(root)
        ram=shapes.pop("ram")
        for group,mesh in (([ram],beam),(list(shapes.values()),frame)):
            box=self.A.BoundBox()
            for shape in group:
                box.add(shape.BoundBox)
            self.assertAlmostEqual(box.XMin,min(v[1] for v in mesh[0]),delta=.1)
            self.assertAlmostEqual(box.YMin,min(-v[0] for v in mesh[0]),delta=.1)
            self.assertAlmostEqual(box.ZMin,min(v[2] for v in mesh[0]),delta=.1)

    def test_native_press_extended_entry_does_not_build_duplicate_mesh(self):
        from pathlib import Path
        from shutil import copytree
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D, ToolKind
        from freecad.bendseq.core.kinematics2d.press_cycle import PressCycleController
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
        from freecad.bendseq.commands.path_review import PressReview
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.integration.dxf_manual import build_session

        root=next(p for p in Path(__file__).resolve().parents if (p/"package.xml").is_file())
        with TemporaryDirectory() as folder:
            library=Path(folder)/"library"
            copytree(root/"freecad/bendseq/resources/default_toollibrary",library)
            for recipe in starter_recipes():
                if recipe.tool_id in {"SMBS_DEMO_P30","SMBS_DEMO_V12"}:
                    create_tool(recipe,library)
            lib=ToolLibrary25D(library)
            punch,=lib.list_tools(ToolKind.PUNCH)
            die,=lib.list_tools(ToolKind.DIE)
            lines=[((0,0),(240,0)),((240,0),(240,100)),((240,100),(0,100)),
                   ((0,100),(0,0)),((60,0),(60,100))]
            session=build_session("Trajectory check",lines,{4:30.},1.5,2.,.4)
            cfg=ClampConfig.from_defaults(tuple(range(-900,901,200)))
            setup=ToolingSetup2D(punch=punch,die=die)
            cycle=PressCycleController(session.controller,setup)
            panel=NS(session=session,tool_library=lib,_virtual_clamps=lambda:cfg,
                     # Deliberately drive a finger inside the sheet boundary.
                     _coin_backgauge_positions=lambda *a,**kw:((-35,35),(60.,0.),""))
            observer=PressReview(panel,"extended",1.,1e-4)
            before=dict(session.fold_state.angles)
            with patch.object(mesh,"_sheet_sample",side_effect=AssertionError("duplicate sheet mesh")), \
                 patch.object(mesh,"_mesh_preparation",side_effect=AssertionError("duplicate tool mesh")):
                report=mesh.screen_mesh_sequence(session,cycle,("B01",),budget_seconds=45.,
                         operation_tools={"B01":setup},virtual_clamps=cfg,
                         mode="extended",observer=observer)
            self.assertEqual(report["completed"],["B01"],report)
            self.assertFalse(report["pending"])
            self.assertEqual(session.fold_state.angles,before)
            result=observer.results["B01"]
            self.assertTrue(result.hit,result.numeric())
            self.assertEqual(report["trajectory"]["B01"],result.numeric())
            self.assertTrue(any(f.get("trajectory") and f["tool"].startswith("gauge:")
                                for f in report["findings"]))
            from freecad.bendseq.ui.operation_checks import mesh_verdicts
            self.assertEqual(mesh_verdicts(report,{"B01":setup})["B01"][0],"collision")
            self.assertTrue(any(r.obstacle.startswith("gauge:") and r.common is not None
                                for r in result.witnesses.values()),result.numeric())
            self.assertIn("die",observer.obstacle_bounds)
            self.assertIn("ram",observer.obstacle_bounds)


class ReviewIdentity(TestCase):
    def test_inflight_frame_edit_and_motion_change_invalidate_inputs(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        from freecad.bendseq.commands.operation_state import cnc_keys
        from test_folding_brake import session
        s=session()
        steps=s.controller.operation_steps
        cfg=NS(config={},assisted_retract_preview_bends=set(),animate_workpiece_transfer=False)
        with TemporaryDirectory() as folder:
            root=Path(folder)
            frame=root/"machine_frame.FCStd"
            frame.write_bytes(b"geometry revision 1")
            p=NS(session=s,execution_mode="FULL",tool_library=NS(library_root=root),
                 tooling_setup=NS(),_virtual_clamps=lambda:None,backgauge_model=None,
                 _effective_operation_orientation_map=dict,_fast_advisory_orientation_keys=set())
            with patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(0.,0.)), \
                 patch("freecad.bendseq.ui.mesh_preferences.trajectory_settings",return_value=("extended",1.)):
                before=cnc_keys(p,cfg,steps,{},1e-4)
                frame.write_bytes(b"geometry revision 2")
                changed=cnc_keys(p,cfg,steps,{},1e-4)
                self.assertNotEqual(before,changed)
                cfg.animate_workpiece_transfer=True
                self.assertNotEqual(changed,cnc_keys(p,cfg,steps,{},1e-4))


class InvariantPairs(TestCase):
    def test_only_same_rigid_group_reuses_confirmed_negative(self):
        try:
            import FreeCAD as A, Part as P
        except ImportError:
            self.skipTest("Native OCC required")
        from unittest.mock import patch
        from freecad.bendseq.commands.path_review import closest
        from freecad.bendseq.core.kinematics2d import native_collision_3d as native
        first=P.makeBox(1,1,1)
        second=P.makeBox(1,1,1,A.Vector(1,0,0))
        crossing=P.makeBox(1,1,1,A.Vector(.5,0,0))
        values=(("first",first),("second",second),("other",crossing))
        groups={"first":0,"second":0,"other":1}
        clear=set()
        result=Result("diagnostic")
        with patch.object(native,"_evaluate_common_volume",wraps=native._evaluate_common_volume) as check:
            list(closest(result,"BENDING",.1,10.,values,values,1e-4,self_check=True,
                         relative_groups=groups,invariant_clear=clear))
            self.assertEqual(check.call_count,3)
            self.assertEqual(clear,{("first","second")})
            list(closest(result,"BENDING",.2,20.,values,values,1e-4,self_check=True,
                         relative_groups=groups,invariant_clear=clear))
            self.assertEqual(check.call_count,5)
        self.assertTrue(result.hit)

    def test_confirmed_pair_pruning_is_phase_local_and_diagnostic_opt_out(self):
        try:
            import FreeCAD as A, Part as P
        except ImportError:
            self.skipTest("Native OCC required")
        from unittest.mock import patch
        from freecad.bendseq.commands import path_review as path
        part=P.makeBox(1,1,1)
        tool=P.makeBox(1,1,1,A.Vector(.5,0,0))
        values=(("first",part),)
        obstacle=(("tool",tool),)
        for mode,expected in (("extended",1),("diagnostic",2)):
            result=Result(mode)
            with patch.object(path,"probe",wraps=path.probe) as check:
                for t in (.1,.2):
                    list(path.closest(result,"BENDING",t,90*t,values,obstacle,1e-4))
                self.assertEqual(check.call_count,expected)
                self.assertTrue(result.hit)
                list(path.closest(result,"RETRACT",0.,90.,values,obstacle,1e-4))
                self.assertEqual(check.call_count,expected+1)
