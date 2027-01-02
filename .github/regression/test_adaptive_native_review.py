"""Real native FreeCAD smoke/parity fixture (no user's production CAD required)."""
import math,time,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch
try:
    import FreeCAD,Part
except ImportError:
    FreeCAD=Part=None
from freecad.bendseq.integration.dxf_manual import build_session
from freecad.bendseq.commands.auto_tooling import candidate_setup,ToolingSetup2D
from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
from freecad.bendseq.integration.parametric_tool_native import create_tool,ToolLibrary25D
from freecad.bendseq.core.kinematics2d.press_cycle import PressCycleController
from freecad.bendseq.core.geometry_backend.io.clamp_validator import load_clamp_config
from freecad.bendseq.ui.coin3d_machine import clamps_on_ram
from freecad.bendseq.folding_brake.kinematics import bend_length
from freecad.bendseq.commands.path_review import PressReview
from freecad.bendseq.commands.parallel_cnc_review import review_steps
from freecad.bendseq.commands import native_review_transport as par

def numeric_evidence(result):
    return dict(numeric=result.numeric(),contacts=list(result.contacts.items()),
        witnesses=[(k,w.points,[None if v is None else par.shape_signature(v) for v in (w.sheet,w.tool,w.common)])
                   for k,w in result.witnesses.items()])
from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import screen_mesh_sequence,run_inline
from freecad.bendseq.core.kinematics2d.worker_budget import automatic_workers
import freecad.bendseq
ASSET=Path(freecad.bendseq.__file__).resolve().parent/'resources/default_toollibrary'

def fixture(folder,n=2,source=None):
    width=40.*(n+1)
    lines=[((0,0),(width,0)),((width,0),(width,100)),((width,100),(0,100)),((0,100),(0,0))]
    lines.extend(((40.*(i+1),0),(40.*(i+1),100)) for i in range(n))
    s=build_session("native-test.dxf",lines,{4+i:15.+5*i for i in range(n)},1.5,2.,.4)
    if source:
        from freecad.bendseq.commands.part_session import build_part_session,is_sheetmetal_unfold
        doc=FreeCAD.openDocument(str(source))
        unfolded=[o for o in doc.Objects if is_sheetmetal_unfold(o)]
        if len(unfolded)!=1:
            raise RuntimeError("Need one saved unfold")
        s=build_part_session(doc,[unfolded[0]])
    clamps=clamps_on_ram(load_clamp_config(ASSET),1965.)
    for recipe in starter_recipes():
        if recipe.tool_id in {'SMBS_DEMO_P30','SMBS_DEMO_V12'}:create_tool(recipe,folder)
    lib=ToolLibrary25D(folder);punch=lib.load_tool('SMBS_DEMO_P30','punch');die=lib.load_tool('SMBS_DEMO_V12','die')
    setups={op.operation_id:candidate_setup(ToolingSetup2D(match_active_bend_length=True),punch,die,bend_length(s,op.bend_id),clamps) for op in s.controller.operation_steps}
    assert all(setups.values())
    order=tuple(setups)
    cyc=PressCycleController(s.controller,next(iter(setups.values())))
    cyc.animate_workpiece_transfer=True
    panel=NS(session=s,tool_library=NS(library_root=ASSET),press_cycle=cyc,_virtual_clamps=lambda:clamps,
         _coin_backgauge_positions=lambda *a,**kw:((),None,'No verified backgauge setting for this timing test'))
    if source:
        panel._activated_unfold=unfolded[0]
    return s,cyc,panel,setups,clamps,order

def run(n=2,gauge=False,mode="extended",source=None,staged=False):
    with TemporaryDirectory() as temp:
        s,cyc,panel,setups,clamps,order=fixture(temp,n,source)
        if staged:
            original=setups["B01"]
            s.controller.add_prebend("B01",7.5)
            s.controller.reorder_operations(("B01.1","B02","B01.2"))
            setups={"B01.1":original,"B02":setups["B02"],"B01.2":original}
            order=tuple(setups)
            cyc=PressCycleController(s.controller,original)
            cyc.animate_workpiece_transfer=True
            cyc.loading_orientation_by_bend={"B02":True,"B01.2":True}
            panel.press_cycle=cyc
        n=len(order)
        if gauge:
            from types import MethodType
            from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
            from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
            stops=tuple(((-35.+i*5,35.+i*5),(60.+i*15,8.+i*4),"") for i in range(n))
            panel.backgauge_model=BackgaugeModel2D(10.,10.,{},cad_geometry_enabled=True,
                cad_station_xm_mm=-35.,cad_second_station_xm_mm=35.,z_min_mm=-20.,z_max_mm=50.)
            panel._coin_backgauge_positions=lambda index,**kw:stops[index]
            mixin=backgauge_preview_mixin(lambda msg:None)
            for name in ("_gauge_limit_geometry","_limit_gauge_height","_stations_in_travel"):
                setattr(panel,name,MethodType(getattr(mixin,name),panel))
        serial=PressReview(panel,mode,1.,1e-4);latest=[]
        def record(*hit):latest[:]=[hit]
        start=time.perf_counter()
        ref=screen_mesh_sequence(s,cyc,order,budget_seconds=math.inf,min_overlap_mm3=1e-4,
          operation_tools=setups,virtual_clamps=clamps,mode=mode,observer=serial,on_collision=record,observer_callback_readonly=True)
        a=time.perf_counter()-start
        print("SERIAL",n,a,ref["reason"],ref["completed"],"findings",len(ref["findings"]),"unresolved",len(ref["unresolved"]),"samples",ref["samples"],flush=True)
        assert not ref["reason"] and ref["completed"]==list(order)
        second=PressReview(panel,mode,1.,1e-4);latest2=[]
        def capture(*hit):latest2[:]=[hit]
        start=time.perf_counter()
        with patch("freecad.bendseq.core.kinematics2d.developer_debug_log.debug_event",side_effect=lambda name,**data: print(name,data,flush=True)):
            result=run_inline(review_steps(panel,s,cyc,order,setups,clamps,second,budget=math.inf,threshold=1e-4,
              cancelled=lambda:False,progress=lambda i,count,k:print("DONE",k,flush=True),capture=capture))
        b=time.perf_counter()-start
        print("PARALLEL",n,b,"serial fallback" if result is None else result["completed"],flush=True)
        if result is None:
            raise AssertionError("Native snapshot fell back")
        result.pop("elapsed_seconds");ref.pop("elapsed_seconds")
        errors=[k for k in ref if par._json(ref[k])!=par._json(result[k])]
        print("FIELDS",errors,flush=True)
        for k in errors:
            print("DIFF",k,str(ref[k])[:500],str(result[k])[:500],flush=True)
        assert not errors
        for key in order:
            assert par._json(numeric_evidence(serial.results[key]))==par._json(numeric_evidence(second.results[key])),key
        assert bool(latest)==bool(latest2)
        if latest:
            assert par._json(latest[0][0])==par._json(latest2[0][0])
            assert [par.shape_signature(x) for x in latest[0][1:]]==[par.shape_signature(x) for x in latest2[0][1:]]
        print("EXACT",n,a,b, "workers",automatic_workers(n,native=True),flush=True)

@unittest.skipIf(FreeCAD is None,"Native FreeCAD required")
class NativeAdaptiveTests(unittest.TestCase):
    def setUp(self):
        if automatic_workers(2,native=True)<2:
            self.skipTest("Insufficient independent native resources")

    def test_incomplete_boundary_never_loses_successor_warning(self):
        from freecad.bendseq.commands.parallel_cnc_review import _Observer,Unavailable
        from freecad.bendseq.commands.path_review import Result
        from freecad.bendseq.ui.operation_editor import label
        obs=_Observer(NS(),{"mode":"extended","lift":1.,"threshold":1e-4,"frame":()},0)
        obs.boundary=1
        previous=Result("extended",warnings=[label("Transfer path incomplete")])
        obs.previous=(0,previous,None,None)
        def caught_route_failure(*args,**kwargs):
            obs.previous=None
            yield None
        with patch.object(PressReview,"__call__",caught_route_failure):
            with self.assertRaises(Unavailable):
                run_inline(obs(1,"B02",NS(phase=NS(value="APPROACH")),None,None,None,0.,lambda:None,{}))
        self.assertFalse(obs.boundary_done)

    def test_exact_native_results(self):
        run(2)

    def test_exact_staged_rotated_results(self):
        run(2,staged=True)

    def test_serial_and_reference_paths_do_not_launch_children(self):
        with TemporaryDirectory() as temp:
            s,cyc,panel,setups,clamps,order=fixture(temp,2)
            for reference,cap in ((True,6),(False,1)):
                obs=PressReview(panel,"extended",1.,1e-4,reference=reference)
                with patch("freecad.bendseq.commands.parallel_cnc_review.automatic_workers",return_value=cap), \
                     patch("freecad.bendseq.commands.parallel_cnc_review.subprocess.Popen") as launch:
                    result=run_inline(review_steps(panel,s,cyc,order,setups,clamps,obs,budget=math.inf,
                        threshold=1e-4,cancelled=lambda:False,progress=lambda *a:None,capture=lambda *a:self.fail("Partial evidence")))
                    self.assertIsNone(result);self.assertEqual(obs.results,{})
                    launch.assert_not_called()

    def test_qt_owner_publishes_only_complete_native_batch(self):
        try:
            from PySide2 import QtCore,QtWidgets
        except ImportError:
            try:from PySide6 import QtCore,QtWidgets
            except ImportError:self.skipTest("Qt host unavailable")
        from threading import get_ident
        from unittest.mock import Mock
        from freecad.bendseq.commands.screen_job import start_screen_job
        app=QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        owner=get_ident()
        with TemporaryDirectory() as temp:
            s,cyc,host,setups,clamps,order=fixture(temp,2)
            panel=QtWidgets.QWidget()
            for key,val in vars(host).items():setattr(panel,key,val)
            panel._screen_job=None
            panel._task_progress_busy=False
            panel._operation_overrides={}
            panel._tool_plan_key=lambda:"plan"
            panel._playback_alive=lambda:True
            panel._qt_is_valid=lambda _:True
            panel._set_task_busy=lambda b:setattr(panel,"_task_progress_busy",b)
            panel._set_task_result=Mock()
            panel.status=Mock()
            reports=[];obs=PressReview(panel,"extended",1.,1e-4)
            def capture(*args):
                self.assertEqual(get_ident(),owner)
            def steps(job):
                result=yield from review_steps(panel,s,cyc,order,setups,clamps,obs,
                   budget=math.inf,threshold=1e-4,cancelled=job.cancelled.is_set,
                   progress=lambda i,n,k:job.progress(i,k,n),capture=capture)
                self.assertEqual(get_ident(),owner)
                job.before_commit()
                reports.append(result)
            start_screen_job(panel,QtCore,QtWidgets,"Native review",len(order),steps)
            try:
                end=time.perf_counter()+60.
                while panel._task_progress_busy and time.perf_counter()<end:
                    app.processEvents()
                    time.sleep(.002)
                self.assertFalse(panel._task_progress_busy)
                self.assertEqual(len(reports),1)
                self.assertIsNotNone(reports[0])
                self.assertEqual(reports[0]["completed"],list(order))
            finally:
                if panel._screen_job is not None:panel._screen_job.close()
                panel.close()


    def test_capacity_loss_before_dispatch_falls_back(self):
        with TemporaryDirectory() as temp:
            s,cyc,panel,setups,clamps,order=fixture(temp,2)
            obs=PressReview(panel,"extended",1.,1e-4)
            with patch("freecad.bendseq.commands.parallel_cnc_review.automatic_workers",side_effect=[2,1,1]), \
                 patch("freecad.bendseq.commands.parallel_cnc_review.available_memory",return_value=1024**3), \
                 patch("freecad.bendseq.commands.parallel_cnc_review.subprocess.Popen") as launch:
                result=run_inline(review_steps(panel,s,cyc,order,setups,clamps,obs,budget=math.inf,
                    threshold=1e-4,cancelled=lambda:False,progress=lambda *a:None,capture=lambda *a:self.fail("Partial evidence")))
                self.assertIsNone(result);self.assertEqual(obs.results,{})
                launch.assert_not_called()


    def test_worker_launch_failure_and_cancel_reap(self):
        import subprocess
        from threading import Event
        with TemporaryDirectory() as temp:
            s,cyc,panel,setups,clamps,order=fixture(temp,2)
            for failure in (True,False):
                cancelled=Event();launched=[]
                obs=PressReview(panel,"extended",1.,1e-4)
                real=subprocess.Popen
                def start(*args,**kwargs):
                    if failure:
                        raise OSError("test child launch failure")
                    p=real(*args,**kwargs);launched.append(p);cancelled.set();return p
                with patch("freecad.bendseq.commands.parallel_cnc_review.subprocess.Popen",side_effect=start), \
                     patch("freecad.bendseq.commands.parallel_cnc_review.automatic_workers",return_value=2), \
                     patch("freecad.bendseq.commands.parallel_cnc_review.available_memory",return_value=4*1024**3):
                    result=run_inline(review_steps(panel,s,cyc,order,setups,clamps,obs,budget=math.inf,
                        threshold=1e-4,cancelled=cancelled.is_set,progress=lambda *a:None,
                        capture=lambda *a:self.fail("Partial evidence")))
                self.assertIsNone(result);self.assertEqual(obs.results,{})
                if not failure:
                    self.assertTrue(launched)
                    self.assertTrue(all(p.poll() is not None for p in launched))


if __name__=="__main__":
    import sys
    run(int(sys.argv[1]) if len(sys.argv)>1 else 2, "--gauge" in sys.argv, "diagnostic" if "--diagnostic" in sys.argv else "extended", Path(sys.argv[sys.argv.index("--source")+1]).resolve() if "--source" in sys.argv else None, "--staged" in sys.argv)
