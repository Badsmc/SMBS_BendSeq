"""Use the existing FAST beam for joint order and station proposals."""
from dataclasses import dataclass, replace
from functools import lru_cache
from math import dist
from time import perf_counter

from .fast_bfm_beam_search import search_fast_candidates
from .machine_pose_solver import loading_fold_state
from .mounted_station_preview import tooling_for_station
from .panel_kinematics import FoldState
from .press_cycle import CyclePhase
from .staged_bends import StagedBendSequenceController
from .station_assignment import station_operation_midpoint
from .station_collision import StationCollisionSampler
from .station_cycle import build_station_cycle


@dataclass(frozen=True)
class StationFastReport:
    candidates: tuple
    search: object
    checks: tuple
    elapsed_seconds: float


def search_station_candidates(setup, session, profiles, meshes, config, *,
                              fixed_orientations=None, weights=None, limit_seconds=30,
                              verification_seconds=15, clock=perf_counter):
    """Bound the search and sample shortlisted candidates using mounted solids.

    Exclude confirmed tool hits. Incomplete or failed screens are recorded and
    don't appear among the candidates that passed the sampled tool checks.
    """
    start = clock()
    source = session.controller
    steps = tuple(source.operation_steps)
    vertices = session.panel_vertices_xy
    tools = {
        station.station_id: tooling_for_station(station, profiles)
        for station in setup.stations if station.enabled
    }
    rejects = {}
    bounds = {station.station_id: station.working_intervals()
              for station in setup.stations if station.enabled}

    @lru_cache(maxsize=256)
    def loading(mask):
        return loading_fold_state(source.fold_state, steps, mask)

    lengths = tuple(dist(*source.fold_state.bends[op.bend_id].axis_xyz) for op in steps)

    def station_options(mask, index, reverse):
        op = steps[index]
        pin = setup.assigned_station(op.operation_id)
        length = lengths[index]
        available = []
        for station in ((pin,) if pin else setup.stations):
            if not station.enabled:
                continue
            sid = station.station_id
            if not any(hi - lo >= length - 1e-7 for lo, hi in bounds[sid]):
                rejects.setdefault((op.operation_id, sid), "station does not cover the bend span")
                continue
            try:
                probe = replace(setup, assignments=((op.operation_id, sid),))
                midpoint = station_operation_midpoint(
                    probe, op, station, tools[sid], loading(mask), {op.operation_id: reverse}, vertices,
                )
            except (ValueError, RuntimeError, KeyError) as exc:
                rejects.setdefault((op.operation_id, sid), str(exc))
                continue
            available.append((sid, midpoint))
        return available

    search = search_fast_candidates(
        source.fold_state, steps, fixed_orientations=fixed_orientations,
        panel_vertices_xy=vertices, weights=weights, limit_seconds=limit_seconds,
        beam_width=32, max_candidates=8, station_options=station_options, clock=clock,
    )
    checks = [{"operation": operation, "station": sid, "status": "FILTERED_GEOMETRY", "reason": reason}
              for (operation, sid), reason in rejects.items()]
    candidates = []
    deadline = clock() + verification_seconds
    sampler = StationCollisionSampler(session.panel_build, meshes)
    for candidate in search.candidates:
        combine = setup.combine_strokes
        while True:
            configuration = replace(setup, combine_strokes=combine)
            status = _screen_station_candidate(
                configuration, source, candidate, profiles, config, vertices, sampler, deadline, clock,
            )
            checks.append(dict(status, assignment=list(candidate.station_assignments),
                               operations=candidate.operation_ids, orientations=candidate.orientations(),
                               combine_strokes=combine))
            if status["status"] == "NO_TOOL_HIT_AT_SAMPLES":
                candidates.append(replace(candidate, evidence="NO_TOOL_HIT_AT_SAMPLES",
                                          combine_station_strokes=combine))
            if combine and status["status"] == "TOOL_HIT" and status.get("shared_strokes"):
                combine = False
                continue
            break
        if status["status"] == "TIME_BUDGET":
            break
    return StationFastReport(tuple(candidates), search, tuple(checks), clock() - start)


def _screen_station_candidate(setup, source, candidate, profiles, config, vertices, sampler, deadline, clock):
    samples_before = sampler.samples
    try:
        state = FoldState(source.fold_state.graph, source.fold_state.fixed_panel)
        sequence = StagedBendSequenceController(state, source.order)
        sequence.restore_operation_snapshot(source.operation_snapshot())
        if sequence.has_stages:
            sequence.reorder_operations(candidate.operation_ids)
        else:
            sequence.set_bend_order(candidate.operation_ids)
        chosen = replace(setup, assignments=candidate.station_assignments)
        cycle, station_ids = build_station_cycle(
            chosen, sequence, profiles, candidate.orientations(), vertices, config,
        )
        shared_strokes = cycle.shared_stroke_for_step is not None
        cycle.play_all()
        last = None
        since_sample = 0
        while True:
            if clock() >= deadline:
                return {"status": "TIME_BUDGET", "samples": sampler.samples - samples_before}
            index, phase = cycle.active_index, cycle.phase
            operation = cycle.sequence.operation_steps[index]
            key = index, phase
            if key != last or since_sample >= 5:
                since_sample = 0
                hit = sampler.sample(
                    cycle.sequence.fold_state, cycle.current_workpiece_placement_3d(), cycle.ram_z_mm,
                    active_station=station_ids[index], active_bend=cycle.stroke_bends(), phase=phase,
                )
                if hit is not None:
                    return {"status": "TOOL_HIT", "samples": sampler.samples - samples_before,
                            "operation": operation.operation_id, "phase": phase.value,
                            "station": hit.station_id, "tool": hit.tool_id, "component": hit.sheet_component,
                            "volume_mm3": hit.volume_mm3, "shared_strokes": shared_strokes}
            if phase == CyclePhase.COMPLETED:
                return {"status": "NO_TOOL_HIT_AT_SAMPLES", "samples": sampler.samples - samples_before}
            last = key
            cycle.advance_time(0.1)
            since_sample += 1
    except (ValueError, RuntimeError, KeyError, AttributeError) as exc:
        return {"status": "UNAVAILABLE", "samples": sampler.samples - samples_before, "reason": str(exc)}
