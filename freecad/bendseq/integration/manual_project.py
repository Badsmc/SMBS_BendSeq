"""Reopen manual imports from their native contour without the original DXF."""
import json


def attach(group, outline, session):
    data = session.unfold_data
    data.source_object, data.unfold_object = outline.Name, group.Name
    group.addProperty("App::PropertyString", "BendSeqFlat", "BendSeq")
    group.BendSeqFlat = json.dumps(dict(
        version=1, label=session.part_label, outline=outline.Name,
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
                            0, 0, profiles=profiles, outline_tolerance=spec["tolerance"])
    data = session.unfold_data
    data.source_object, data.unfold_object = outline.Name, group.Name
    return session
