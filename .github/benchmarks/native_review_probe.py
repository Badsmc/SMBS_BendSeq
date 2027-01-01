"""Run from the checkout with PYTHONPATH set to its root in a FreeCAD Python.

Compare every field of a two-bend CNC report, except elapsed time. The two
single-row invalidations exercise opposite ends of the same transfer.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import FreeCAD  # Load native types before Part and the workbench modules.
import Part

from freecad.bendseq.commands.auto_tooling import candidate_setup, ToolingSetup2D
from freecad.bendseq.commands.path_review import PressReview
from freecad.bendseq.commands.review_cache import matching, remember
from freecad.bendseq.core.geometry_backend.io.clamp_validator import load_clamp_config
from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import screen_mesh_sequence, PressCycleController
from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
from freecad.bendseq.integration.dxf_manual import build_session
from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
from freecad.bendseq.ui.coin3d_machine import clamps_on_ram, load_gauge_envelope


def check(folder):
    root = Path(__file__).resolve().parents[2]/"freecad/bendseq/resources/default_toollibrary"
    profile = [((0,0),(140,0)), ((140,0),(140,100)), ((140,100),(0,100)),
               ((0,100),(0,0)), ((45,0),(45,100)), ((100,0),(100,100))]
    session = build_session("Example",profile,{4:30,5:-30},1.5,2.,.4)
    clamps = clamps_on_ram(load_clamp_config(root),1965.)
    panel = SimpleNamespace(
        session=session,tool_library=SimpleNamespace(library_root=root),
        backgauge_model=SimpleNamespace(z_min_mm=-20.,z_max_mm=80.),
        _virtual_clamps=lambda:clamps,
        _coin_backgauge_positions=lambda i,**kw:((0.,),(80.-20*i,1.),""),
        _gauge_limit_geometry=lambda *a:(*load_gauge_envelope(root),(),()),
        _limit_gauge_height=lambda index,position,*a,**kw:(position,""))
    for recipe in starter_recipes():
        if recipe.tool_id in {"SMBS_DEMO_P30","SMBS_DEMO_V12"}:
            create_tool(recipe,folder)
    lib = ToolLibrary25D(folder)
    setup = candidate_setup(ToolingSetup2D(match_active_bend_length=True),
                            lib.load_tool("SMBS_DEMO_P30","punch"),
                            lib.load_tool("SMBS_DEMO_V12","die"),100,clamps)
    cycle = panel.press_cycle = PressCycleController(session.controller,setup)
    cycle.animate_workpiece_transfer = True
    keys = {"B01":1,"B02":2}

    def run(title,ids,expected,*,reference=False):
        observer = PressReview(panel,"extended",1.,1e-4,reuse=matching(panel,ids,1.),reference=reference)
        if tuple(observer.reuse)!=expected:
            raise AssertionError((title,tuple(observer.reuse),expected))
        data = screen_mesh_sequence(
            session,cycle,tuple(ids),operation_tools=dict.fromkeys(ids,setup),virtual_clamps=clamps,
            mode="extended",observer=observer,on_collision=lambda *a:None,budget_seconds=180)
        print(title,round(data.pop("elapsed_seconds"),4),"s",tuple(observer.reuse),flush=True)
        if data["completed"]!=list(ids) or data["reason"]:
            raise AssertionError(data["reason"] or data["pending"])
        if title=="cold":
            remember(panel,ids,observer,data)
        return data

    baseline = run("cold",keys,())
    for name,ids,reused in (("warm",keys,tuple(keys)),("recheck B02",dict(keys,B02=3),("B01",)),
                            ("recheck B01",dict(keys,B01=4),("B02",)),("reference",keys,())):
        result = run(name,ids,reused,reference=name=="reference")
        if result!=baseline:
            raise AssertionError((name,[k for k in baseline if result.get(k)!=baseline[k]]))
    print("All report fields match except elapsed time.")


if __name__=="__main__":
    with TemporaryDirectory() as folder:
        check(folder)
