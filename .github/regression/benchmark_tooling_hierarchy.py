"""Native OCC controlled benchmark, not a real press-brake cycle or CAD job.

From the repository root with FreeCAD/Part importable, run:
    PYTHONPATH=. python .github/regression/benchmark_tooling_hierarchy.py [baseline_sha]

The baseline must be present in local Git history. Both versions use the
same 32 punches, 8 obstructing dies, one clear die, real box meshes and
OCC overlap confirmation. A fixed synthetic pose isolates search overhead.
"""
import subprocess, sys, types
from collections import namedtuple
from statistics import median
from time import perf_counter
from unittest.mock import patch
from types import SimpleNamespace as NS
import FreeCAD as App
import Part
from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d.native_tool_loader import LoadedTool

old=types.ModuleType('freecad.bendseq.commands._old_auto_tooling');old.__package__=auto.__package__
exec(compile(subprocess.check_output(['git','show',(sys.argv[1] if len(sys.argv)>1 else '6c9eac28')+':freecad/bendseq/commands/auto_tooling.py']),'<base>','exec'),old.__dict__)
pose=namedtuple('Pose','rotation translation')(((1,0,0),(0,1,0),(0,0,1)),(0,0,0))
sheet=Part.makeBox(100,30,2)
vertices,facets=sheet.tessellate(.1)
triangles=tuple(('panel',tuple(tuple(vertices[i]) for i in f)) for f in facets)
# Intersecting die crosses sheet, clear tools are geometrically separate.
shapes={**{f'D{i}':Part.makeBox(100,10,5,App.Vector(-90+i,4,0)) for i in range(8)},
        'D8':Part.makeBox(100,10,5,App.Vector(0,50,0))}
profiles=[NS(kind=auto.ToolKind.PUNCH,tool_id=f'P{i}',validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED) for i in range(32)]
for p in profiles: shapes[p.tool_id]=Part.makeBox(100,10,5,App.Vector(0,0,20))
profiles.extend(NS(kind=auto.ToolKind.DIE,tool_id=d,validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED) for d in (f'D{i}' for i in range(9)))
trees={}
for p in profiles:
    shape=shapes[p.tool_id];kind=p.kind.value.lower()
    native=LoadedTool(p.tool_id,p.kind.value,'',shape,shape,0,90)
    _,tree=mesh._prepared_mesh(kind,native,lambda:None,True)
    trees[p.tool_id]=native,tree

class Panels:
    def prepare_steps(self,*args):
        yield None; return {}, {'panel':sheet}

class Cycle:
    upper_z_mm=contact_z_mm=bottom_z_mm=1.
    active_bend_id='B01'; current_angle_deg=target_angle_deg=0.
    coupled_kinematics=NS(stroke_for_angle=lambda _:0.)
    def __init__(self,sequence,tooling,config):self.sequence,self.tooling=sequence,tooling
    def _sync_bounds_and_orientation_for_active_bend(self):pass
    def current_workpiece_placement_3d(self):return pose

def native_trees(tooling,*args,**kwargs):
    yield None;return {k:trees[getattr(tooling,k).tool_id] for k in ('punch','die')}

def run(mod):
    state=NS(bends={'B01':NS(axis_xyz=((0,0,0),(100,0,0)))},angles={'B01':0.},transforms={'panel':pose},set_angle=lambda *_:None)
    sequence=NS(fold_state=state,reset=lambda:None,select_operation=lambda _:None,active_operation_id='B01')
    preview=NS(sequence=sequence,tooling=auto.ToolingSetup2D(match_active_bend_length=True),config=None,loading_orientation_by_bend={},assisted_retract_preview_bends=set())
    step=NS(operation_id='B01',bend_id='B01')
    results=[]
    def screen(*args,**kw):
        r=mesh.screen_mesh_sequence(*args,**kw)
        assert not r['unresolved'] and (r['completed'] or r['reason']=='FIRST_CONFIRMED_COLLISION'),r
        results.append(r);return r
    with patch.multiple(mesh,PressCycleController=Cycle,_native_tool_trees=native_trees,_sheet_triangles=lambda *args:triangles),patch.object(mod,'PanelGeometry',Panels),patch.object(mod,'screen_mesh_sequence',screen):
        start=perf_counter(); chosen,blocked,errors=mod.select_tools(NS(fold_state=state),preview,(step,),profiles,30,.001,lambda *_:None);elapsed=perf_counter()-start
    assert not blocked and not errors,(blocked,errors)
    return elapsed,len(results),sum(r['samples'] for r in results),[(k,v.punch.tool_id,v.die.tool_id) for k,v in chosen.items()]
for mod in (old,auto):
    rows=[run(mod) for _ in range(3)]
    print(mod.__name__, 'median ms',round(median(r[0] for r in rows)*1000,3),'screens/samples/chosen',rows[0][1:])
    if mod is old: before=rows[0][-1]
    else: assert before==rows[0][-1]
