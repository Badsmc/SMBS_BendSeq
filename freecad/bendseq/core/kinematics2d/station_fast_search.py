"""FAST shortlist for an existing immutable station allocation.

Proxy checks use the assigned pair; installed neighbor collision evidence
comes only from station Mesh. Candidates are validated on isolated cycles.
"""
from dataclasses import dataclass
from time import monotonic
from .fast_bfm_beam_search import search_fast_candidates
from .mounted_station_preview import tooling_for_station
from .panel_kinematics import FoldState
from .staged_bends import StagedBendSequenceController
from .station_cycle import build_station_cycle


@dataclass(frozen=True)
class StationFastResult:
    candidates: tuple
    report: object
    rejected: tuple


def search_station_candidates(session, setup, profiles, pinned, weights, config, *,
                              limit_seconds=15.0, station_change_weight=8.0,
                              trace=lambda *a,**k:None):
    source = session.controller
    ops = tuple(source.operation_steps)
    mapping = {}
    tooling = {}
    for op in ops:
        station = setup.assigned_station(op.operation_id)
        if station is None:
            raise ValueError(f"{op.operation_id}: missing station")
        mapping[op.operation_id] = station.station_id
        if station.station_id not in tooling:
            tooling[station.station_id] = tooling_for_station(station,profiles)
    per_op = {op:tooling[sid] for op,sid in mapping.items()}
    trace("STARTED", assignments=mapping, pinned=pinned, weights=weights,
          station_change_weight=station_change_weight, budget_s=limit_seconds)
    start = monotonic()
    state = FoldState(source.fold_state.graph,source.fold_state.fixed_panel)
    report = search_fast_candidates(state,ops,fixed_orientations=pinned,
        panel_vertices_xy=session.panel_vertices_xy,weights=weights,
        tooling_by_operation=per_op,station_by_operation=mapping,
        station_change_weight=station_change_weight,
        limit_seconds=limit_seconds,beam_width=32,max_candidates=5)
    trace("REPORT", report=report.to_dict())
    accepted,rejected=[],[]
    by_id={op.operation_id:op for op in ops}
    for candidate in report.candidates:
        if monotonic()-start > limit_seconds+5:
            trace("VALIDATION_LIMIT", accepted=len(accepted))
            break
        try:
            ordered=[by_id[i] for i in candidate.operation_ids]
            physical=list(dict.fromkeys(op.bend_id for op in ordered))
            isolated=StagedBendSequenceController(FoldState(state.graph,state.fixed_panel),physical)
            isolated.restore_operation_snapshot([op.to_dict() for op in ordered])
            cycle,ids=build_station_cycle(setup,isolated,profiles,candidate.orientations(),
                                           session.panel_vertices_xy,config)
            accepted.append(candidate)
            trace("CANDIDATE_ACCEPTED", candidate=candidate.to_dict(),stations=ids,
                  midpoint_xm=[x for _,x in cycle.operation_setup],
                  evidence="POSES_ONLY_NEIGHBOR_COLLISIONS_UNVERIFIED")
        except (ValueError,RuntimeError,KeyError,TypeError) as exc:
            rejected.append((tuple(candidate.operation_ids),str(exc)))
            trace("CANDIDATE_REJECTED",candidate=candidate.to_dict(),reason=str(exc))
    trace("FINISHED",accepted=len(accepted),rejected=rejected,elapsed_s=monotonic()-start)
    return StationFastResult(tuple(accepted),report,tuple(rejected))
