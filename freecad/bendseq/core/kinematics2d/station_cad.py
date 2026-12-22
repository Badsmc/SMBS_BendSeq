"""One physical CAD row for all renderers and native checks."""
from dataclasses import replace


def load_row(stack, kind, library_root, ram_z):
    import FreeCAD as App
    import Part
    from .native_tool_loader import load_native_die, load_native_punch
    active = stack.layout.active(kind)[0]
    loaded = {}
    for p, path in stack.row(kind):
        options = dict(section_spans_xm=(p.span,), library_root=library_root)
        if kind == "punch":
            windows = ((p.side, p.cut, p.low, p.high),) if p.side else ()
            tool = load_native_punch(path, ram_z_mm=ram_z, reverse_punch=p.reverse,
                                     relief_windows=windows, **options)
        else:
            tool = load_native_die(path, **options)
        box = tool.machine_shape.BoundBox
        if abs(box.XMin-p.span[0]) > .001 or abs(box.XMax-p.span[1]) > .001:
            raise ValueError(f"{p.tool} · CAD X")
        loaded[p] = tool

    def datum(tool):
        box = tool.machine_shape.BoundBox
        return box.ZMax if kind == "punch" else box.ZMin

    base = loaded[active]
    shapes, sections = [], []
    for tool in loaded.values():
        shape = tool.machine_shape.copy()
        shape.translate(App.Vector(0, 0, datum(base)-datum(tool)))
        shapes.append(shape)
        for section in tool.sections:
            sections.append(replace(section, section_id=f"{tool.tool_id}_{len(sections)+1}"))
    shape = Part.Compound(shapes) if len(shapes) > 1 else shapes[0]
    if shape.isNull() or not shape.isValid() or not shape.Solids:
        raise ValueError(f"{kind} · CAD")
    return replace(base, machine_shape=shape, sections=tuple(sections),
                   span_xm=(sections[0].span_xm[0], sections[-1].span_xm[1]),
                   length_mm=sum(p.length for p in loaded),
                   mesh_generation=tuple((p, tool.mesh_generation) for p,tool in loaded.items()),
                   working_sections=tuple(sec for p in stack.layout.active(kind) for sec in loaded[p].sections),
                   validity_proof=None, relief_windows=())


def clamp_obstacle(tooling, punch, virtual_clamps=None):
    import FreeCAD as App
    import Part
    if getattr(tooling, "station_layout", None):
        config = tooling.station_layout.config
        spans = tooling.tool_assembly.clamp_spans_xm
    else:
        from .tooling_assembly import clamp_spans_for_centres
        config = virtual_clamps
        spans = clamp_spans_for_centres(config.centres_mm, config.width_mm)
    z = punch.machine_shape.BoundBox.ZMax
    boxes = [Part.makeBox(b-a, config.depth_mm, config.height_mm,
                          App.Vector(a, -config.depth_mm/2, z))
             for a,b in spans]
    return replace(punch, machine_shape=Part.Compound(boxes), relief_windows=(),
                   mesh_generation=("clamps", tuple(spans), config.depth_mm, config.height_mm, z),
                   validity_proof=None, sections=())


def stack_contact(tools, ram_z, minimum, kinds=("punch", "clamps")):
    """Check all mounted tools against each other at a sampled ram height."""
    from .native_tool_loader import set_punch_ram_z
    from .native_collision_3d import _evaluate_common_volume
    die = tools["die"][0].machine_shape
    for kind in kinds:
        tool = tools[kind][0]
        if tool.machine_shape.BoundBox.ZMin + ram_z - tool.ram_z_mm >= die.BoundBox.ZMax:
            continue
        moved = set_punch_ram_z(tool, ram_z).machine_shape
        volume, bounds, common = _evaluate_common_volume(
            die, moved, include_bbox=True, include_shape=True)
        if volume > minimum:
            return kind, volume, bounds, die, moved, common
    return None
