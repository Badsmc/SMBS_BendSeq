"""Join only equal bend profiles interrupted by proven internal cutouts."""
from dataclasses import replace
from math import dist


def join_slots(records, holes):
    import FreeCAD as App
    import Part
    groups = []
    for r in records:
        a, b = r.start_xyz, r.end_xyz
        for group in groups:
            seed = group[0]
            if any(abs(getattr(seed,k)-getattr(r,k)) > 1e-7 for k in
                   ("source_angle_deg","radius_mm","thickness_mm","k_factor_ansi")):
                continue
            x,y,_ = seed.start_xyz
            dx,dy,_ = (v-u for u,v in zip(seed.start_xyz,seed.end_xyz))
            if all(abs((p[0]-x)*dy-(p[1]-y)*dx) < 1e-6*seed.length_mm for p in (a,b)):
                group.append(r)
                break
        else:
            groups.append([r])
    merged, removed, slots, probes = {}, set(), {}, {}
    for group in groups:
        if len(group)<2:
            continue
        first = group[0]
        axis = max(range(2),key=lambda i:abs(first.start_xyz[i]-first.end_xyz[i]))
        direction = 1 if first.end_xyz[axis]>first.start_xyz[axis] else -1
        def key(p):
            return direction*p[axis]
        spans = sorted((sorted((r.start_xyz,r.end_xyz),key=key) for r in group),
                       key=lambda pair:key(pair[0]))
        found = {}
        for (_,a),(b,_) in zip(spans,spans[1:]):
            if key(b)-key(a)<1e-6:
                break
            gap = Part.makeLine(App.Vector(*a[:2],0), App.Vector(*b[:2],0))
            hits = [i for i,h in enumerate(holes) if h.BoundBox.intersect(gap.BoundBox)
                    and abs(h.common(gap).Length-gap.Length)<1e-5]
            if len(hits)!=1:
                break
            found[hits[0]] = holes[hits[0]]
        else:
            a,b = spans[0][0], spans[-1][1]
            merged[first.bend_id] = replace(first,start_xyz=a,end_xyz=b,length_mm=dist(a,b))
            removed.update(r.bend_id for r in group[1:])
            slots.update(found)
            probes[first.bend_id] = tuple(p[:2] for p in max(spans,key=lambda pair:dist(*pair)))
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
