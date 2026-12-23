"""Reopen manual imports from their native contour without the original DXF."""
import json


def stable_ring(points):
    """Fingerprint a closed contour independently of OCC's first vertex and winding."""
    ring = tuple((round(x, 8) or 0., round(y, 8) or 0.) for x, y in points)
    start = min(range(len(ring)), key=ring.__getitem__)
    ring = ring[start:] + ring[:start]
    return min(ring, ring[:1] + ring[:0:-1])


def attach(group, outline, session):
    data = session.unfold_data
    data.source_object, data.unfold_object = outline.Name, group.Name
    group.addProperty("App::PropertyString", "BendSeqFlat", "BendSeq")
    group.BendSeqFlat = json.dumps(dict(
        version=1, compact=data.compact, label=session.part_label, outline=outline.Name,
        thickness=data.thickness_mm, axes=data.input_axes, tolerance=data.tolerance,
    ), allow_nan=False)
    group.setEditorMode("BendSeqFlat", 1)


def reopen(group):
    import Part
    from .dxf_manual import DxfCurve, build_session
    spec = json.loads(group.BendSeqFlat)
    if spec["version"] != 1:
        raise ValueError("BendSeqFlat version")
    outline = next(obj for obj in group.Group if obj.Name == spec["outline"])
    lines = []
    for edge in outline.Shape.Edges:
        if isinstance(edge.Curve, Part.Line):
            lines.append(tuple((v.Point.x, v.Point.y) for v in edge.Vertexes))
        else:
            lines.append(DxfCurve(edge.copy()))
    angles, profiles = {}, {}
    for points, angle, profile in spec["axes"]:
        angles[len(lines)] = angle
        profiles[len(lines)] = tuple(profile)
        lines.append(tuple(map(tuple, points)))
    session = build_session(spec["label"] + ".dxf", lines, angles, spec["thickness"],
                            0, 0, profiles=profiles, outline_tolerance=spec["tolerance"],
                            compact=spec.get("compact", False))
    data = session.unfold_data
    data.source_object, data.unfold_object = outline.Name, group.Name
    return session

def contour_fingerprint(shape):
    """Use trimmed world-space curves, independent of redundant OCC locations."""
    import Part
    edges = shape.Edges
    curves = Part.Compound([e.Curve.toShape(e.FirstParameter, e.LastParameter) for e in edges])
    # Match the eight decimal places of the FCStd geometry manifest.
    def normalized(token):
        try:
            return str(round(float(token), 8) or 0.)
        except ValueError:
            return token
    topology = [(w.isClosed(), len(w.Edges)) for w in shape.Wires]
    return (repr(topology) + " " + " ".join(map(normalized,
            curves.exportBrepToString().split()))).encode("utf-8")
