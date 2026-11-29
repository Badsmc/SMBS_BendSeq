"""Bounded layout + sequence + sampled Mesh review without live mutations."""
from copy import copy
from dataclasses import dataclass
from time import monotonic
from .panel_kinematics import FoldState
from .staged_bends import StagedBendSequenceController
from .station_fast_search import search_station_candidates
from .station_mesh_screen import screen_station_sequence
from .auto_tool_retry import mesh_outcome
from .station_layout import validate_station_layout


@dataclass(frozen=True)
class ReviewedPlan:
    setup: object
    candidate: object
    status: str
    report: dict | None


def isolated_session(session,candidate):
    ops={op.operation_id:op for op in session.controller.operation_steps}
    ordered=[ops[i] for i in candidate.operation_ids]
    if len(ordered)!=len(ops) or len(set(candidate.operation_ids))!=len(ops):
        raise ValueError("Candidate must be a complete operation permutation")
    state=FoldState(session.fold_state.graph,session.fold_state.fixed_panel)
    sequence=StagedBendSequenceController(state,list(dict.fromkeys(op.bend_id for op in ordered)))
    sequence.restore_operation_snapshot([op.to_dict() for op in ordered])
    result=copy(session)
    result.fold_state=state
    result.controller=sequence
    return result


def review_plans(session,setups,profiles,stock,clamps,pinned,weights,config,*,
                 library_root=None,backgauge_model=None,budget_s=90.,mesh_budget_s=60.,
                 min_overlap_mm3=1e-4,trace=lambda *a,**k:None,progress=None):
    start=monotonic()
    candidates=[]
    for i,setup in enumerate(tuple(setups)[:3]):
        remaining=budget_s-(monotonic()-start)
        if remaining<=0: break
        try:
            validate_station_layout(setup,stock,clamps)
            result=search_station_candidates(session,setup,profiles,pinned,weights,config,
                limit_seconds=min(8.,remaining),trace=lambda e,**d:trace("FAST_"+e,layout=i,**d))
            candidates.extend(ReviewedPlan(setup,c,"NOT_CHECKED",None) for c in result.candidates[:2])
        except Exception as exc:
            import traceback
            trace("LAYOUT_ERROR",layout=i,error=str(exc),traceback=traceback.format_exc())
    candidates.sort(key=lambda x:(len(x.setup.stations),x.candidate.estimated_cost))
    first,extra=[],[]
    for item in candidates:
        (extra if any(a.setup==item.setup for a in first) else first).append(item)
    queue=(first+extra)[:3]
    reviewed=[]
    for i,item in enumerate(queue):
        remaining=budget_s-(monotonic()-start)
        if remaining<=0:
            reviewed.append(item)
            continue
        try:
            isolated=isolated_session(session,item.candidate)
            isolated.station_draft=item.setup
            report=screen_station_sequence(isolated,item.setup,profiles,stock,clamps,item.candidate.orientations(),config,
                library_root=library_root,backgauge_model=backgauge_model,
                budget_seconds=min(mesh_budget_s,remaining/(len(queue)-i)),
                min_overlap_mm3=min_overlap_mm3,progress=progress,
                trace=lambda e,**d:trace("MESH_"+e,attempt=i+1,**d))
            status=mesh_outcome(report,item.candidate.operation_ids)
            reviewed.append(ReviewedPlan(item.setup,item.candidate,status,report))
            trace("ATTEMPT",attempt=i+1,status=status,order=item.candidate.operation_ids)
        except Exception as exc:
            import traceback
            reviewed.append(ReviewedPlan(item.setup,item.candidate,"ERROR",None))
            trace("ATTEMPT_ERROR",attempt=i+1,error=str(exc),traceback=traceback.format_exc())
    reviewed.extend(x for x in candidates if x not in queue)
    ranking={"SAMPLED_NO_COLLISION":0,"INCOMPLETE":1,"CONDITIONAL":2,"NOT_CHECKED":3,"ERROR":4,"CONFIRMED_COLLISION":5}
    result=tuple(sorted(reviewed,key=lambda x:(ranking.get(x.status,4),len(x.setup.stations),x.candidate.estimated_cost)))
    trace("FINISHED",elapsed_s=monotonic()-start,results=[dict(status=x.status,order=x.candidate.operation_ids) for x in result])
    return result
