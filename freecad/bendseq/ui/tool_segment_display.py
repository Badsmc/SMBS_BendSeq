"""Cached display groups derived from the exact native tooling meshes."""

PALETTES = {
    'punch': ((0.85, 0.36, 0.22), (0.98, 0.82, 0.22), (0.52, 0.25, 0.66)),
    'die': ((0.20, 0.49, 0.67), (0.25, 0.78, 0.48), (0.60, 0.34, 0.80)),
}


def segment_color(kind, index):
    colors = PALETTES[kind]
    return colors[index % len(colors)]


def native_display_sections(tool, triangles):
    """Partition existing facets by axial section; never tessellate or alter solids."""
    sections = tuple(tool.sections)
    if not sections:
        return ((0, tool.span_xm, triangles),)
    groups = [[] for _ in sections]
    for triangle in triangles:
        x = sum(v[0] for v in triangle) / 3
        # Facets belong to individual extruded sections, including their end caps.
        index = min(range(len(sections)), key=lambda i: max(
            sections[i].span_xm[0] - x, x - sections[i].span_xm[1], 0))
        groups[index].append(triangle)
    return tuple((i, section.span_xm, tuple(group))
                 for i, (section, group) in enumerate(zip(sections, groups)) if group)


def section_boundary_edges(span, triangles):
    """Exterior edges of both section end caps, without triangulation diagonals."""
    from collections import Counter
    caps, rims = Counter(), set()
    for triangle in triangles:
        for x in span:
            on = [abs(v[0]-x) < 1e-5 for v in triangle]
            if sum(on) < 2:
                continue
            for i, a in enumerate(triangle):
                b = triangle[(i+1)%3]
                if not on[i] or not on[(i+1)%3] or a == b:
                    continue
                edge = tuple(sorted(tuple(round(c, 6) for c in point) for point in (a, b)))
                if all(on):
                    caps[edge] += 1
                else:
                    # Virtual cuts have a rim on the side faces but no cap.
                    rims.add(edge)
    return tuple(sorted(rims | {edge for edge, count in caps.items() if count == 1}))


def segment_strip(kind, text, palette=None):
    """Use the same left-to-right colour key as the 3D assembly."""
    labels = text.split(" + ")
    if len(labels) < 2:
        return text
    chips = []
    for index, label in enumerate(labels):
        if palette is None:
            color = "#%02x%02x%02x" % tuple(round(c*255) for c in segment_color(kind, index))
        else:
            from .visual_palette import segment_role
            color = palette[segment_role(kind, index)]
        chips.append(f'<span style="color:{color}">■</span>{label}')
    return " + ".join(chips)


def suggested_sections(workspace, bend_length):
    """Cache the stock planner's visual proposal; never apply a physical assembly."""
    from pathlib import Path
    from freecad.bendseq.core.kinematics2d.segment_assembly_planner import plan_pair_for_bend
    from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampValidatorError

    setup = workspace.tooling_setup
    if setup.tool_assembly is not None:
        return None
    root = Path(workspace.tool_library.library_root)
    paths = [root / 'config.json']
    for kind in ('punch', 'die'):
        tool = getattr(setup, kind)
        if tool is None:
            return None
        from freecad.bendseq.user_data_migration import relocated_path
        paths.append(Path(relocated_path(tool.source_file)).with_suffix('.tooling.json'))
    stamps = tuple((str(p), p.stat().st_mtime_ns if p.exists() else None) for p in paths)
    machine = getattr(getattr(workspace, '_preview_3d', None), '_machine', None)
    clamp_spans = tuple(getattr(machine, 'clamp_spans', ()))
    key = (id(setup.punch), id(setup.die), stamps,
           repr(getattr(workspace, '_project_clamp_config', None)), clamp_spans)
    cache = getattr(workspace, '_segment_display_cache', None)
    if cache is None or cache[0] != key:
        cache = (key, {})
        workspace._segment_display_cache = cache
    plans = cache[1]
    if bend_length not in plans:
        try:
            from dataclasses import replace
            punch, die, config = workspace._tool_assembly_inputs(require_pair=False)
            if not config.centres_mm and clamp_spans:
                config = replace(config, positions_mm=tuple((a+b)/2 for a,b in clamp_spans))
            plan = plan_pair_for_bend(punch, die, bend_length, config)
            punch_plan = plan.get('punch_preview', plan)
            sections = {}
            for kind, source in (('punch', punch_plan), ('die', plan)):
                spans = tuple((item['start_x_mm'], item['end_x_mm'])
                              for item in source.get(kind + '_segments', ()))
                if spans:
                    sections[kind] = spans
            plans[bend_length] = sections or None
        except (OSError, ValueError, RuntimeError, ClampValidatorError):
            plans[bend_length] = None
    return plans[bend_length]


def virtual_display_sections(triangles, spans):
    """Split display triangles at stock seams without changing native surfaces."""
    def clip(vertices, edge, sign):
        out = []
        for a, b in zip(vertices, vertices[1:] + vertices[:1]):
            if sign * (a[0] - edge) >= 0:
                out.append(a)
            if (a[0] - edge) * (b[0] - edge) < 0:
                t = (edge - a[0]) / (b[0] - a[0])
                out.append((edge, a[1] + t*(b[1]-a[1]), a[2] + t*(b[2]-a[2])))
        return out

    for index, (left, right) in enumerate(spans):
        facets = []
        for tri in triangles:
            polygon = clip(tri, left, 1) if index else tri
            if index + 1 < len(spans):
                polygon = clip(polygon, right, -1)
            for i in range(1, len(polygon)-1):
                facets.append((polygon[0], polygon[i], polygon[i+1]))
        if facets:
            yield index, (left, right), facets


def punch_marks(tooling, length, parts=None):
    """Label the installed ends using the same machine-X convention as Mesh."""
    if tooling.punch is None:
        return None
    if tooling.match_active_bend_length:
        from ..core.kinematics2d.virtual_segments import layout, cutouts
        if parts is None:
            saved = getattr(tooling, "virtual_segments", ())
            parts = saved[0] if saved else layout(tooling.punch, length, punch=True)
        widths = cutouts(parts)
    else:
        from ..core.kinematics2d.segment_assembly_planner import punch_cutouts
        widths = punch_cutouts(tooling)
        spans = tooling.punch_section_spans_xm
        length = spans[-1][1] - spans[0][0] if spans else tooling.punch.length_mm
    if widths and isinstance(length, (int, float)) and sum(widths) < length - 1e-6:
        return widths
    return None


def mark_label(widths, translate, tooling=None):
    from ..core.kinematics2d.horn_punch import relief_windows
    measured = {side: (low, high) for side, _, low, high in relief_windows(tooling)}
    labels = [translate("horn_cut")]
    for side, size in zip(("left", "right"), widths):
        if not size:
            continue
        limits = measured.get(side)
        height = f"Z {limits[0]:g}–{limits[1]:g}" if limits else translate("conditional")
        labels.append(f"{translate(side)} {size:g} {translate('unit_mm')} · {height}")
    return " · ".join(labels)


def marked_sections(tool, triangles, spans, widths):
    """Split only display facets, retaining the segment index on both sides."""
    groups = (virtual_display_sections(triangles, spans) if spans
              else native_display_sections(tool, triangles))
    low, high = tool.span_xm
    left, right = widths or (0, 0)
    for index, (a, b), facets in groups:
        if not widths or left + right >= high - low - 1e-6:
            yield index, (a, b), facets, False
            continue
        limits = [a, *(x for x in (low + left, high - right) if a < x < b), b]
        for _, span, piece in virtual_display_sections(facets, tuple(zip(limits, limits[1:]))):
            marked = span[1] <= low + left or span[0] >= high - right
            yield index, span, piece, marked


def profile_faces(tooling, length, marks, sections=None, ram_z=None):
    """Apply the same display bands when native CAD meshes are unavailable."""
    from dataclasses import replace
    from ..core.kinematics2d.preview_mesh_3d import build_tool_preview_faces
    sections = dict(sections or {})
    station = getattr(tooling, "station_xm_mm", 0.)
    if station and tooling.match_active_bend_length:
        for kind in ("punch", "die"):
            size = (tooling.die_length_override_mm if kind == "die" else tooling.length_override_mm) or length
            sections.setdefault(kind, ((station-size/2, station+size/2),))
    marked = set()
    indices = []
    if marks:
        spans = sections.get("punch") or tooling.punch_section_spans_xm
        if not spans:
            size = length if tooling.match_active_bend_length else tooling.punch.length_mm
            spans = ((station-size / 2, station+size / 2),)
        low, high = spans[0][0] + marks[0], spans[-1][1] - marks[1]
        divided = []
        for i, (a, b) in enumerate(spans):
            limits = [a, *(x for x in (low, high) if a < x < b), b]
            for start, end in zip(limits, limits[1:]):
                if end <= low or start >= high:
                    marked.add(len(divided))
                indices.append(i)
                divided.append((start, end))
        sections["punch"] = tuple(divided)
    faces = build_tool_preview_faces(tooling, active_bend_length_mm=length,
                                    punch_ram_z_mm=ram_z, section_preview=sections or None)
    if not marks:
        return faces
    result = []
    for face in faces:
        if face.kind.startswith("punch_") and not face.kind.endswith("_seam"):
            kind = "punch_conditional" if face.section_index in marked else face.kind
            face = replace(face, kind=kind, section_index=indices[face.section_index])
        result.append(face)
    return tuple(result)
