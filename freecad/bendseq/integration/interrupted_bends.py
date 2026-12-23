"""Join only equal bend profiles interrupted by proven internal cutouts."""
from dataclasses import replace
from math import dist


def join_slots(records, holes, *, members=None):
    import FreeCAD as App
    import Part
    groups = []
    for r in records:
        a, b = r.start_xyz, r.end_xyz
        for group in groups:
            seed = group[0]
            if any(abs(getattr(seed,k)-getattr(r,k)) > 1e-7 for k in
                   ("source_angle_deg", "fold_angle_deg", "radius_mm", "inner_radius_mm",
                    "thickness_mm", "k_factor_ansi")):
                continue
            x,y,_ = seed.start_xyz
            dx,dy,_ = (v-u for u,v in zip(seed.start_xyz,seed.end_xyz))
            if all(abs((p[0]-x)*dy-(p[1]-y)*dx) < 1e-6*seed.length_mm for p in (a,b)):
                group.append(r)
                break
        else:
            groups.append([r])
    merged, removed, slots, probes = {}, set(), {}, {}
    # Native BoundBox computes geometry on access. Reuse the same immutable
    # cutout bounds across every gap, but still require the exact OCC common.
    holes = tuple(holes)
    hole_bounds = tuple(hole.BoundBox for hole in holes) if any(len(g) > 1 for g in groups) else ()
    for group in groups:
        if len(group)<2:
            continue
        first = group[0]
        axis = max(range(2),key=lambda i:abs(first.start_xyz[i]-first.end_xyz[i]))
        direction = 1 if first.end_xyz[axis]>first.start_xyz[axis] else -1
        def key(p):
            return direction*p[axis]
        spans = sorted(((sorted((r.start_xyz, r.end_xyz), key=key), r) for r in group),
                       key=lambda item: key(item[0][0]))
        # An unrelated break on the same axis must not cancel a valid run.
        run = []
        def flush():
            if len(run) < 2:
                return
            ids = {r.bend_id for _, r in run}
            seed = next(r for r in group if r.bend_id in ids)
            a, b = run[0][0][0], run[-1][0][1]
            if key(seed.start_xyz) > key(seed.end_xyz):
                a, b = b, a
            merged[seed.bend_id] = replace(seed, start_xyz=a, end_xyz=b, length_mm=dist(a,b))
            removed.update(ids - {seed.bend_id})
            longest = max((pair for pair, _ in run), key=lambda pair:dist(*pair))
            probes[seed.bend_id] = tuple(p[:2] for p in longest)
            if members is not None:
                members.append(tuple(r.bend_id for r in group if r.bend_id in ids))

        for pair, record in spans:
            if run:
                a, b = run[-1][0][1], pair[0]
                hits = []
                if key(b)-key(a) >= 1e-6:
                    gap = Part.makeLine(App.Vector(*a[:2],0), App.Vector(*b[:2],0))
                    bounds, length = gap.BoundBox, gap.Length
                    hits = [i for i,(h, box) in enumerate(zip(holes, hole_bounds))
                            if box.intersect(bounds)
                            and abs(h.common(gap).Length-length) < min(1e-5, length/2)]
                if len(hits) == 1:
                    slots[hits[0]] = holes[hits[0]]
                else:
                    flush()
                    run.clear()
            run.append((pair, record))
        flush()
    return tuple(merged.get(r.bend_id,r) for r in records if r.bend_id not in removed), tuple(slots.values()), probes


def resolve(unfold, doc, records, internal_wires=()):
    """Prefer the same transformed sheet that produced the bend axes."""
    import Part
    from ..core.kinematics2d.developer_debug_log import debug_event
    result = (tuple(records), (), {})
    source = "unfold"
    if internal_wires:
        result = join_slots(records, [Part.Face(w) for w in internal_wires if w.isClosed()])
    if not result[1]:
        for entry in getattr(unfold, "UnfoldSketches", ()) or ():
            if isinstance(entry, (tuple,list)) and entry:
                entry = entry[0]
            obj = doc.getObject(entry) if isinstance(entry,str) else entry
            if obj and any("_Sketch_Internal" in getattr(obj,k,"") for k in ("Name","Label")):
                source = "sketch"
                result = join_slots(records, [Part.Face(w) for w in obj.Shape.Wires if w.isClosed()])
                break
    debug_event("UNFOLD_AXES", source=source, wires=len(internal_wires),
                fragments=len(records), axes=len(result[0]), slots=len(result[1]),
                grouped=list(result[2]))
    return result

def preview_groups(drawing):
    """Link edits only across verified holes. Final build rechecks the active geometry."""
    if len(drawing.angles) < 2:
        return
    import Part
    from .dxf_manual import outline_faces
    from .sheetmetal_unfold_reader import BendRecord2D
    try:
        # Keep original indexes while skipping labels and bend geometry.
        skip = set(drawing.angles)
        skip.update(i for i, layer in enumerate(drawing.layers) if layer in drawing.annotations)
        _, holes = outline_faces(drawing.lines, skip)
        if not holes:
            return
        layers = {}
        for i, value in drawing.angles.items():
            a, b = drawing.lines[i]
            if dist(a,b) <= 1e-6:
                continue
            # Provisional axes only. Never assign an inferred angle to unknown rows.
            record = BendRecord2D(str(i), 0., 0., 0., dist(a,b), (*a,0.), (*b,0.),
                                  drawing.thickness, 0., 0., 0.)
            key = drawing.layers[i], value, drawing.profiles.get(i)
            layers.setdefault(key, []).append(record)
        groups = []
        for records in layers.values():
            join_slots(records, holes, members=groups)
        for group in groups:
            indexes = tuple(map(int, group))
            drawing.groups.update(dict.fromkeys(indexes, indexes))
    except (ValueError, RuntimeError, Part.OCCError):
        # The editor still needs to open for layer selection and gap repair.
        return
