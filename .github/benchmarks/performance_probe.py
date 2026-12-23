"""Reproducible, offline development-only benchmark; timing is not a CI gate.

Run from repository root with PYTHONPATH=. python .github/benchmarks/performance_probe.py.
Optionally pass --log local-debug.json to compare reconstructed numeric gauge
geometry from a PART_GEOMETRY_LOADED event (not original CAD or a production plan).
"""
import argparse
import gc
import json
from math import copysign, radians
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
import sys
from time import perf_counter
import tracemalloc
from types import SimpleNamespace as NS
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import gauge_preview as gauge
from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d.bend_zone import bend_parameters, make_bend_zone
from freecad.bendseq.core.kinematics2d.panel_graph import GraphEdge, PanelGraph
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState


def measure(fn, repetitions=5):
    timings = []
    for _ in range(repetitions):
        start = perf_counter()
        fn()
        timings.append((perf_counter() - start) * 1000)
    return round(median(timings), 3)


def memory(fn):
    gc.collect()
    tracemalloc.start()
    value = fn()
    retained, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del value
    return dict(retained_kib=round(retained / 1024, 2), peak_kib=round(peak / 1024, 2))


def replay_session(data):
    panels = {k: tuple(map(tuple, values)) for k, values in data["panel_vertices"].items()}
    edges = []
    for row in data["bends"]:
        angle, t, radius = (row[k] for k in ("angle_deg", "thickness_mm", "inner_radius_mm"))
        k = (row["bend_allowance_mm"] / radians(abs(angle)) - radius) / t
        axis = tuple(map(tuple, row["axis_xyz"]))
        zone = make_bend_zone(row["id"], tuple(p[:2] for p in axis), bend_parameters(
            copysign(180 - abs(angle), angle), radius if angle > 0 else radius + t, t, k))
        a, b = row["fixed_panel"], row["moving_panel"]
        if sum(zone.signed_offset(p) for p in panels[b]) < 0:
            a, b = b, a
        edges.append(GraphEdge(row["id"], a, b, angle, axis, zone))
    state = FoldState(PanelGraph(panels, edges), data["fixed_panel"])
    order = tuple(sorted(state.bends))
    steps = tuple(NS(operation_id=bid, bend_id=bid, target_angle_deg=state.bends[bid].angle_deg)
                  for bid in order)
    return NS(graph=state.graph, fixed_panel=state.fixed_panel, fold_state=state,
              panel_vertices_xy=panels, bend_order=order, controller=NS(operation_steps=steps))


def synthetic_session():
    # 12 parallel, alternating signed folds in a long perforation-free strip.
    t, r, k, pitch = 1.5, 1., .31, 32.
    half = radians(90) * (r + k*t) / 2
    panels = {}
    bends = []
    for i in range(13):
        left = i*pitch + (half if i else 0)
        right = (i+1)*pitch - (half if i < 12 else 0)
        panels[str(i)] = ((left,0.), (right,0.), (right,240.), (left,240.))
        if i:
            a = 90. if i % 2 else -90.
            x = i*pitch
            bends.append(dict(id=f"B{i:02}", angle_deg=a, thickness_mm=t, inner_radius_mm=r,
                              bend_allowance_mm=2*half, fixed_panel=str(i-1), moving_panel=str(i),
                              axis_xyz=((x,240.,0.), (x,0.,0.))))
    return replay_session(dict(panel_vertices=panels, bends=bends, fixed_panel="0"))


def gauge_probe(session):
    cache = gauge.GaugeProjectionCache()
    orientations = dict.fromkeys(session.bend_order, False)
    last = session.bend_order[-1]

    def project(cached):
        lower = {}
        values, errors = gauge.sequenced_gauge_envelopes(
            session, finger_count=2, reverse_axis_by_bend=orientations,
            lower_by_bend=lower, gauge_bounds=(0., 200., -10., 10., -7., 7.),
            projection_cache=cache if cached else None)
        assert not errors, errors
        return values, lower

    assert project(False) == project(True)
    uncached = measure(lambda: project(False))
    repeated = measure(lambda: project(True))
    def change_orientation(cached):
        orientations[last] = not orientations[last]
        return project(cached)
    # Force each edit to a previously unseen variant with a fresh prefix-only cache.
    edits = []
    for _ in range(5):
        cache = gauge.GaugeProjectionCache()
        project(True)
        start = perf_counter()
        changed = change_orientation(True)
        edits.append((perf_counter() - start) * 1000)
        assert changed == project(False)
    return dict(operations=len(session.bend_order), all_ms=uncached,
                unchanged_ms=repeated, last_orientation_edit_ms=round(median(edits),3))


def mesh_probe():
    chunks = []
    for component in range(18):
        x, y = (-20., 20.) if component == 0 else (component*35., 200.)
        pts = tuple((x+i*.8, y+j*.8, -1. if i%2 else 1.) for i in range(26) for j in range(26))
        facets = tuple(f for i in range(25) for j in range(25) for a in (i*26+j,)
                       for f in ((a,a+1,a+26),(a+1,a+27,a+26)))
        chunks.append((str(component), pts, facets))
    triangle = ((0.,20.,0.),(10.,20.,0.),(0.,30.,0.))
    tree = mesh._tree([(mesh._bounds(triangle),triangle)],lambda:None)
    trees = tuple((kind,tree) for kind in ("punch","die","clamps"))

    def flat():
        return tuple((component,tuple(pts[i] for i in f)) for component,pts,facets in chunks for f in facets)
    def indexed():
        with patch.object(mesh,"_sheet_geometry",return_value=iter(chunks)):
            return mesh.run_inline(mesh._sheet_sample(None,None,None,None,lambda:None))
    def screen(sample):
        return [mesh._crossing_pairs(sample,trees,(),stroke,float("inf"),lambda:False,indexed=True)
                for stroke in (0.,.25,.5,.75,1.)*3]

    raw, compact = flat(), indexed()
    assert tuple(compact) == raw and screen(raw) == screen(compact)
    return dict(triangles=len(raw), scans=15, exhaustive_ms=measure(lambda:screen(raw)),
                indexed_ms=measure(lambda:screen(compact)), flat_extra=memory(flat), indexed_extra=memory(indexed))


def tooling_probe():
    from freecad.bendseq.commands import auto_tooling as auto
    from freecad.bendseq.core.kinematics2d import segment_assembly_planner as planner, virtual_segments
    stock = {f"D{i}": [dict(length_mm=size, quantity=5) for size in (5,10,15+i,20,25,30,35,40)]
             for i in range(4)}
    steps = [NS(operation_id=f"B{i}", bend_id=f"B{i}") for i in range(12)]
    session = NS(fold_state=NS(bends={step.bend_id:NS(axis_xyz=((0,0,0),(180,0,0))) for step in steps}))
    cycle = NS(tooling=auto.ToolingSetup2D(match_active_bend_length=True),
               loading_orientation_by_bend={step.bend_id:False for step in steps})
    tools = [NS(kind=auto.ToolKind.PUNCH, tool_id="P", validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)]
    tools.extend(NS(kind=auto.ToolKind.DIE,tool_id=d,validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
                 for d in stock)

    def simulate():
        screened = []
        def screen(session, cycle, ops, operation_tools, **kw):
            op, = ops
            die = operation_tools[op].die.tool_id
            screened.append((op,die,cycle.loading_orientation_by_bend[op]))
            hit = int(op[1:])%4 != int(die[1:])
            return dict(samples=15,findings=[dict(tool="die")] if hit else [], conditional_findings=[],
                        pending=[], unresolved=[],reason="")
        def inventory(profile):
            return ("LOADED","",stock[profile.tool_id]) if profile.tool_id in stock else ("NO_CAD","",[])
        with patch.object(virtual_segments,"inventory",side_effect=inventory),                 patch.object(auto,"screen_mesh_sequence",side_effect=screen),                 patch.object(auto,"_die_layouts",wraps=auto._die_layouts) as solve:
            chosen, blocked, errors = auto.select_tools(
                session,cycle,steps,tools,30,.001,lambda *_:None,selected_orientations={})
            assert not blocked and not errors
            assert {k:v.die.tool_id for k,v in chosen.items()} == {f"B{i}":f"D{i%4}" for i in range(12)}
            return dict(die_solves=solve.call_count, screen_calls=len(screened))
    details = simulate()
    details["synthetic_selection_ms"] = measure(simulate,3)
    with TemporaryDirectory() as root:
        path = Path(root) / "probe.FCStd"
        path.with_suffix(".tooling.json").write_text(json.dumps({"metadata":{"segments":[
            dict(length_mm=i*5,quantity=5) for i in range(1,41)]}}),encoding="utf-8")
        expected = planner.read_positions(path)
        assert len(expected) == 40
        def read_stock():
            for _ in range(1000):
                assert planner.read_positions(path) == expected
        details["1000_stock_reads_ms"] = measure(read_stock)
    return details


def startup_probe():
    # Measure module import only, not the native FreeCAD GUI startup.
    snippet = """from time import perf_counter
import sys
start=perf_counter()
import freecad.bendseq
import freecad.bendseq.workbench
assert 'freecad.bendseq.commands.pressbrake_2d' not in sys.modules
assert 'freecad.bendseq.integration.dxf_manual' not in sys.modules
print((perf_counter()-start)*1000)
"""
    return round(median(float(subprocess.check_output([sys.executable,"-c",snippet],text=True).strip())
                        for _ in range(5)), 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, action="append", default=[])
    args = parser.parse_args()
    result = dict(import_ms=startup_probe(), mesh=mesh_probe(), tooling=tooling_probe(),
                  gauge_synthetic=gauge_probe(synthetic_session()))
    for index, log in enumerate(args.log):
        events = json.loads(log.read_text(encoding="utf-8-sig"))["events"]
        captures = [row["data"] for row in events if row.get("event") == "PART_GEOMETRY_LOADED"]
        # Never output source paths or actual coordinates.
        result[f"reconstructed_log_{index+1}"] = [gauge_probe(replay_session(data)) for data in captures]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
