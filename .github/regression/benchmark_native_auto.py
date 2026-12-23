"""Real FreeCAD/OCC one-bend Auto Tooling benchmark (synthetic DXF geometry).

From repository root, with FreeCAD and Part importable, run:
    PYTHONPATH=. python .github/regression/benchmark_native_auto.py [baseline_sha]

Baseline commit must be in local Git history. Comparison uses the same native
CAD loader, Part solids, 15 samples per candidate and exact OCC overlap checks;
only Auto Tooling selection code differs. No mock geometric or collision results.
This headless Linux measurement is not a Windows GUI timing guarantee.
"""
import sys, types, subprocess, tempfile, time, statistics, shutil
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
import FreeCAD as App, Part
from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.integration.dxf_manual import build_session
from freecad.bendseq.core.kinematics2d.press_cycle import PressCycleController, CycleConfig
from freecad.bendseq.core.kinematics2d import native_tool_loader as loader, mesh_sequence_screen as mesh
from freecad.bendseq.commands import auto_tooling as auto
root=Path(tempfile.mkdtemp(prefix="bendseq-auto-benchmark-"))
for d in ('temp','data'): (root/d).mkdir(exist_ok=True)
App.ConfigSet('TempPath',str(root/'temp'));App.ParamGet('User parameter:BaseApp/Preferences/General').SetString('TempPath',str(root/'temp'));App.ConfigSet('UserAppData',str(root/'data'))
old=types.ModuleType('freecad.bendseq.commands.auto_tooling_old');old.__package__=auto.__package__;exec(compile(subprocess.check_output(['git','show',(sys.argv[1] if len(sys.argv)>1 else '05e355dbc054eac79edaadb4a04766523a588590')+':freecad/bendseq/commands/auto_tooling.py']),'<base>','exec'),old.__dict__)
with tempfile.TemporaryDirectory(dir=root) as library:
    for r in starter_recipes():
        if r.tool_id in {'SMBS_DEMO_P30','SMBS_DEMO_P88','SMBS_DEMO_V12'}:
            path=create_tool(replace(r,length=400.),library);write_inventory(path,[dict(length_mm=400,quantity=2)])
    lib=ToolLibrary25D(library); tools=tuple(lib.list_tools()); print([(p.tool_id,p.validation_status.value) for p in tools],flush=True)
    clamps=ClampConfig.from_defaults((-200.,0.,200.))
    def run(mod):
        loader.clear_native_tool_cache()
        if hasattr(mesh._mesh_state,'cache'):mesh._mesh_state.cache.clear()
        corners=[(0,0),(100,0),(100,205),(0,205),(0,0)]
        lines=list(zip(corners,corners[1:]))+[((40,0),(40,205))]
        session=build_session('native 205 probe',lines,{4:-90.},1.5,2.,.4)
        base=mod.independent_search_base(auto.ToolingSetup2D());cycle=PressCycleController(session.controller,base,CycleConfig())
        cycle.loading_orientation_by_bend={'B01':False}
        trials=[]; screens=[]
        def log(event,**kw):
            if event=='AUTO_TOOLING_TRIAL':trials.append(kw)
            if event=='AUTO_TOOLING_SCREEN':screens.append(kw)
        orientation={}; reasons={}
        with patch.object(mod,'is_debug_log_enabled',lambda:True),patch.object(mod,'debug_event',log),patch.object(mod,'_resources',lambda _:None):
            st=time.perf_counter();chosen,blocked,errors=mod.select_tools(session,cycle,session.controller.operation_steps,tools,120.,.001,lambda *_:None,clamps=clamps,selected_orientations=orientation,reasons=reasons,limits=(0.,0.)); elapsed=time.perf_counter()-st
        print(mod.__name__,round(elapsed,4),'chosen',[(k,v.punch.tool_id,v.die.tool_id,v.punch_section_spans_xm,v.die_section_spans_xm,v.station_xm_mm) for k,v in chosen.items()],orientation,blocked,errors,'reasons',reasons,flush=True)
        print('trials',[(t['punch'],t['die'],t['reverse_axis'],t['result'],round(t['elapsed_seconds'],4),{k:round(v,4) for k,v in t.get('stage_seconds',{}).items()}) for t in trials],flush=True)
        print('screens',[(s['samples'],s['occ_calls'],s['occ_seconds'],s['reason'],len(s['findings']),len(s['unresolved'])) for s in screens],flush=True)
        return elapsed,[(k,v.punch.tool_id,v.die.tool_id,v.punch_section_spans_xm,v.die_section_spans_xm,v.station_xm_mm) for k,v in chosen.items()],orientation,blocked,errors
    results={mod.__name__:[run(mod) for _ in range(3)] for mod in (old,auto)}
    for k,v in results.items():print(k,'median',statistics.median(r[0] for r in v),flush=True)
    assert all(r[1:]==next(iter(results.values()))[0][1:] for v in results.values() for r in v)

shutil.rmtree(root, ignore_errors=True)
