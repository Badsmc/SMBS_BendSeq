"""Common flat-pattern input. Coordinates in mm, angles measured from flat."""
import re
from math import dist
from dataclasses import dataclass, field
from .sheetmetal_unfold_reader import read_unfold, UnfoldReadError


@dataclass
class Drawing:
    lines: list
    layers: list
    angles: dict = field(default_factory=dict)
    profiles: dict = field(default_factory=dict)
    thickness: float = 1.5
    warning: str = ""


def layer_angle(layer):
    # Avoid interpreting identifiers (B01, layer 90, V12) as angle metadata.
    m = re.fullmatch(r"(?:BEND|FOLD|\u0413\u0418\u0411)[ _:]*(?:(UP|DOWN|\u0412\u0412\u0415\u0420\u0425|\u0412\u041d\u0418\u0417)[ _:]*)?"
                     r"([+-]?\d+(?:[.,]\d+)?)\s*(?:\xb0|DEG)?",layer.strip(),re.I)
    if not m:
        return None
    direction, raw = m.groups()
    angle = float(raw.replace(",","."))
    if direction:
        down = direction.upper() in ("DOWN","\u0412\u041d\u0418\u0417")
        if raw.startswith(("+","-")) and (angle<0) != down:
            return None
        angle = -abs(angle) if down else abs(angle)
    return angle if 0 < abs(angle) < 180 else None


def from_unfold(obj):
    from .dxf_manual import DxfCurve
    from ..ui.localization import tr
    import Part
    drawing = Drawing([],[])
    def contour(shape, layer):
        for edge in shape.Edges:
            points = tuple((v.Point.x,v.Point.y) for v in edge.Vertexes)
            drawing.lines.append(points if isinstance(edge.Curve,Part.Line) and len(points)==2
                                 else DxfCurve(edge.copy()))
            drawing.layers.append(layer)
    try:
        data = read_unfold(obj.Name,obj.Document)
        if data.sketch_outline is None:
            raise UnfoldReadError(tr("no_dxf_outline_edges_check_enabled_layers_and_lines"))
    except UnfoldReadError as exc:
        # Manual input remains available from explicitly linked separated sketches.
        drawing.warning = str(exc)
        linked = {}
        for link in getattr(obj,"UnfoldSketches",()) or ():
            if isinstance(link,(tuple,list)):
                link = link[0]
            sketch = obj.Document.getObject(link) if isinstance(link,str) else link
            if not sketch:
                continue
            for value in (sketch.Name,sketch.Label):
                role = re.search(r"_Sketch(_Internal|_Bends)?\d*$",value)
                if role:
                    key = role[1] or "outer"
                    if key in linked:
                        raise ValueError(value)
                    linked[key] = sketch.Shape
                    break
        if not {"outer","_Bends"} <= linked.keys():
            raise
        for key in ("outer","_Internal","_Bends"):
            if key in linked:
                contour(linked[key],key)
        drawing.angles = {i:None for i,k in enumerate(drawing.layers) if k=="_Bends"}
        return drawing
    contour(data.sketch_outline,tr("outline_and_holes"))
    for wire in data.internal_wires:
        contour(wire,"Internal")
    drawing.thickness = data.thickness_mm
    for bend in data.bends:
        i = len(drawing.lines)
        drawing.lines.append((bend.start_xyz[:2],bend.end_xyz[:2]))
        drawing.layers.append(tr("bend_lines"))
        drawing.angles[i] = bend.fold_angle_deg
        drawing.profiles[i] = (bend.inner_radius_mm,bend.k_factor_ansi,
                               bend.bend_id in (data.probes or {}))
    return drawing


def active_input(drawing, enabled, excluded):
    from ..ui.localization import tr
    indices = [i for i,k in enumerate(drawing.layers) if k in enabled and i not in excluded]
    mapping = {old:new for new,old in enumerate(indices)}
    angles = {mapping[i]:v for i,v in drawing.angles.items() if i in mapping}
    if not angles or not all(angles.values()):
        raise ValueError(tr("assign_a_bend_on_an_enabled_layer"))
    return ([drawing.lines[i] for i in indices], angles,
            {mapping[i]:v for i,v in drawing.profiles.items() if i in mapping})


def prepare_axes(lines, angles, thickness, radius, k, profiles, holes):
    from .interrupted_bends import join_slots
    from .sheetmetal_unfold_reader import BendRecord2D
    from math import copysign
    records = []
    for n,(index,angle) in enumerate(angles.items(),1):
        a,b = lines[index]
        inner,factor,split = profiles.get(index,(radius,k,False))
        record = BendRecord2D(f"B{n:02d}",copysign(180-abs(angle),angle),angle,
                       inner if angle>0 else inner+thickness,dist(a,b),(*a,0.),(*b,0.),
                       thickness,factor,inner,0.)
        if split and holes:
            from dataclasses import replace
            import FreeCAD as App
            import Part
            line = Part.makeLine(App.Vector(*a,0),App.Vector(*b,0))
            parts = [line]
            for hole in holes:
                if line.BoundBox.intersect(hole.BoundBox):
                    parts = [e for part in parts for e in part.cut(hole).Edges]
            if len(parts)>1:
                for j,edge in enumerate(parts):
                    u,v = (tuple(vertex.Point) for vertex in edge.Vertexes)
                    records.append(replace(record,bend_id=record.bend_id+(f".{j}" if j else ""),
                                           start_xyz=u,end_xyz=v,length_mm=edge.Length))
                continue
        records.append(record)
    bends,slots,probes = join_slots(records,holes) if holes else (records,(),{})
    axes = tuple((r.start_xyz[:2],r.end_xyz[:2]) for r in bends)
    return axes,bends,slots,probes


def choose_input(gui,qt,parent,read_lines,unsupported):
    from ..commands.part_session import is_sheetmetal_unfold
    from ..ui.localization import tr
    selected = [o for o in gui.Selection.getSelection() if is_sheetmetal_unfold(o) and not getattr(o, "BendSeqFlat", "")]
    if len(selected)==1:
        obj = selected[0]
        options = ["Unfold \xb7 "+obj.Label,"DXF"]
        choice,ok = qt.QInputDialog.getItem(parent,"DXF / Unfold",tr("flat_source"),options,0,False)
        if not ok:
            return None
        if choice==options[0]:
            return obj.Label,from_unfold(obj)
    path,_ = qt.QFileDialog.getOpenFileName(parent,tr("dxf_flat_pattern"),"","DXF (*.dxf)")
    if not path:
        return None
    layers = []
    lines = read_lines(path,layers=layers,unsupported=unsupported)
    angles = {}
    for i,layer in enumerate(layers):
        if not isinstance(lines[i],tuple):
            continue
        angle = layer_angle(layer)
        if angle is not None or re.fullmatch(r"(?:BEND|FOLD)(?:[ _](?:LINES?|UP|DOWN))?",layer.strip(),re.I):
            angles[i] = angle
    return path,Drawing(lines,layers,angles)
