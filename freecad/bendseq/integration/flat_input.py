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
    annotations: set = field(default_factory=set)
    groups: dict = field(default_factory=dict)
    grouped: bool = True
    required: set = field(default_factory=set)

    def members(self, index, excluded):
        group = self.groups.get(index) if self.grouped else None
        if group and all(self.angles.get(i) == self.angles.get(index)
                         and (i in excluded) == (index in excluded) for i in group):
            return group
        return (index,)

    def rows(self, excluded):
        rows, seen = [], set()
        for i in self.angles:
            if i not in seen:
                rows.append(i)
                seen.update(self.members(i, excluded))
        return rows

    def span(self, index, excluded):
        points = [p for j in self.members(index, excluded) for p in self.lines[j]]
        a = max(points, key=lambda p: dist(points[0], p))
        return a, max(points, key=lambda p: dist(a, p))

    def assign(self, index, angle, excluded):
        for i in self.members(index, excluded):
            if angle or i in self.groups or i in self.required:
                self.angles[i] = angle or None
            else:
                self.angles.pop(i, None)

    def exclude(self, index, excluded, hide):
        indices = self.members(index, excluded)
        (excluded.update if hide else excluded.difference_update)(indices)


def layer_angle(layer):
    # Avoid interpreting identifiers (B01, layer 90, V12) as angle metadata.
    layer = re.sub(r"^.*_Sketch_(?=Bends?[ _:])", "", layer.strip(), flags=re.I)
    # FreeCAD appends a numeric suffix to duplicate sketch names.
    if re.fullmatch(r"Bends\d+", layer, re.I):
        return None
    m = re.fullmatch(r"(?:BENDS?|FOLD|\u0413\u0418\u0411)[ _:]*(?:(UP|DOWN|\u0412\u0412\u0415\u0420\u0425|\u0412\u041d\u0418\u0417)[ _:]*)?"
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
        drawing.required = set(drawing.angles)
        from .interrupted_bends import preview_groups
        preview_groups(drawing)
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
    drawing.required = set(drawing.angles)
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


def prepare_axes(lines, angles, thickness, radius, k, profiles, holes, *, compact=True):
    from .interrupted_bends import join_slots
    from .sheetmetal_unfold_reader import BendRecord2D
    from math import copysign
    records = []
    hole_bounds = None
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
            line_bounds = line.BoundBox
            if hole_bounds is None:
                hole_bounds = tuple((hole, hole.BoundBox) for hole in holes)
            for hole, bounds in hole_bounds:
                if line_bounds.intersect(bounds):
                    # Only fragments that might meet this cutout enter OCC;
                    # keep separated material segments in their original order.
                    parts = [edge for part in parts
                             for edge in (part.cut(hole).Edges if part.BoundBox.intersect(bounds) else (part,))]
            if len(parts)>1:
                for j,edge in enumerate(parts):
                    u,v = (tuple(vertex.Point) for vertex in edge.Vertexes)
                    records.append(replace(record,bend_id=record.bend_id+(f".{j}" if j else ""),
                                           start_xyz=u,end_xyz=v,length_mm=edge.Length))
                continue
        records.append(record)
    bends,slots,probes = join_slots(records,holes) if holes else (records,(),{})
    if compact:
        from dataclasses import replace
        ids = {r.bend_id: f"B{i:02d}" for i, r in enumerate(bends, 1)}
        bends = tuple(replace(r, bend_id=ids[r.bend_id]) for r in bends)
        probes = {ids[key]: value for key, value in probes.items()}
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
        if (angle is not None or re.search(r"(?:^|_)Bends?\d*$", layer.strip(), re.I)
                or re.fullmatch(r"(?:.*_Sketch_)?(?:BENDS?|FOLD)(?:[ _:].*)?", layer.strip(), re.I)):
            angles[i] = angle
    drawing = Drawing(lines, layers, angles)
    drawing.required = set(angles)
    drawing.annotations = {k for k in layers if re.search(r"(?:^|_)Labels\d*$", k, re.I)}
    from .interrupted_bends import preview_groups
    preview_groups(drawing)
    return path, drawing
