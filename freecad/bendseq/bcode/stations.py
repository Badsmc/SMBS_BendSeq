"""Resolve portable layouts against local stock and physical clamp geometry."""
from collections import Counter
from dataclasses import dataclass, field, replace
from math import dist

from .model import Piece, Station
from .validator import station, require, number
from ..core.geometry_backend.io.clamp_validator import PunchSegment, ClampValidatorError
from ..core.kinematics2d.segment_assembly_planner import _validate_clamps
from ..core.kinematics2d.tooling_assembly import ToolAssembly, clamp_spans_for_centres
from ..core.kinematics2d.physical_validation_25d import _source_path
from ..user_data_migration import relocated_path
from ..core.kinematics2d.punch_orientation import oriented_punch
from ..core.kinematics2d.virtual_segments import inventory


@dataclass(frozen=True)
class BoundStation:
    layout: Station
    config: object
    sources: tuple
    shortfall: tuple
    die_envelope: tuple = ()
    profiles: tuple = field(default=(), compare=False, hash=False, repr=False)

    def row(self, kind):
        paths = dict(self.sources)
        return tuple((p, paths[p]) for p in self.layout.row(kind))


def stock(library, *, selected=None, tools=None):
    profiles, available = {}, Counter()
    # Explicit assignment reads just the requested catalogue entries afresh.
    # An editor listing can still use the existing library cache.
    if tools is None:
        tools = (library.list_tools() if selected is None else
                 (library.load_tool(name, kind.upper(), use_cache=False)
                  for kind, name in sorted(set(selected))))
    for profile in tools:
        if _source_path(profile) is None:
            continue
        kind = profile.kind.value.lower()
        state, _, rows = inventory(profile)
        if state == "NO_SIDECAR" and number(profile.length_mm):
            rows = [dict(length_mm=profile.length_mm, quantity=1)]
        for row in rows:
            part = Piece(kind, profile.tool_id, 0., row["length_mm"], False,
                         row.get("cutout_side") or "", row.get("cutout_mm", 0.),
                         row.get("cutout_bottom_mm") or 0., row.get("cutout_top_mm") or 0.)
            if part.length <= 0 or (part.side and not 0 < part.low < part.high):
                continue
            profiles[part] = profile
            available[part] += row["quantity"]
    return profiles, available


def machine(panel):
    from ..ui.coin3d_machine import clamps_on_ram, mount_width
    config = panel._virtual_clamps()
    viewer = getattr(panel, "_preview_3d", None)
    width = getattr(getattr(viewer, "_machine", None), "ram_mount_width", 0.)
    if not width:
        width = mount_width(getattr(panel.tool_library, "library_root", None))
    config = clamps_on_ram(config, width)
    require(config and config.centres_mm, "CLAMPS · configure machine first")
    return config, width


def _supports(layout, config, width):
    require(len(layout.clamps) == len(config.centres_mm), "CLAMPS · count")
    try:
        # Explicit stations may close the automatic spacing down to physical contact.
        fixed = replace(config, gap_between_mm=0., positions_mm=layout.clamps, clamp_count=0, repositionable=False,
                        joints_must_be_on_clamps=True)
        centres = sorted(layout.clamps)
        for i, (left, right) in enumerate(zip(centres, centres[1:]), 1):
            gap = right-left-fixed.width_mm
            require(gap >= fixed.gap_between_mm-1e-6,
                    f"CLAMPS {i} ↔ {i+1} · {gap:.3f} mm < {fixed.gap_between_mm:g} mm")
        spans = clamp_spans_for_centres(layout.clamps, fixed.width_mm)
        if width:
            require(all(abs(x) <= width/2+1e-6 for span in spans for x in span)
                    and all(abs(x) <= width/2+1e-6 for p in layout.pieces for x in p.span),
                    "X · outside machine")
        chain = []
        for p in layout.row("punch"):
            if chain and p.span[0] > chain[-1].end_mm+1e-6:
                require(_validate_clamps(tuple(chain), fixed), "CLAMPS · " + str(chain[0].start_mm))
                chain.clear()
            chain.append(PunchSegment(*p.span))
        require(_validate_clamps(tuple(chain), fixed), "CLAMPS · " + str(chain[0].start_mm))
        return fixed, spans
    except ClampValidatorError as exc:
        raise ValueError(str(exc)) from exc


def _die_envelope(tools, active):
    """Conservative transverse limit for fingers over mixed-height lower stations."""
    dies = {p.tool: profile for p, profile in tools.items() if p.kind=="die"}
    if len(dies) == 1 or not hasattr(active, "local_polygons"):
        return ()
    profiles = [profile.local_polygons()[0] for profile in dies.values()]
    base = min(z for _,z in active.local_polygons()[0])
    top = base + max(max(z for _,z in row)-min(z for _,z in row) for row in profiles)
    xs = [x for row in profiles for x,_ in row]
    return ((min(xs),base),(max(xs),base),(max(xs),top),(min(xs),top))


def compile_station(panel, step, layout, *, resources=None):
    """Produce the normal operation setup. No alternate collision or press-cycle engine."""
    from ..ui.mesh_preferences import shortfall_limits
    station(layout)
    (config, width), (profiles, counts) = resources or (machine(panel), stock(panel.tool_library))
    remaining, sources, tools = counts.copy(), [], {}
    for p in layout.pieces:
        key = replace(p, x=0., reverse=False)
        require(remaining[key] > 0, f"{p.tool} · {p.length:g} · stock")
        remaining[key] -= 1
        tools[p] = profiles[key]
        sources.append((p, str(relocated_path(profiles[key].source_file))))
    fixed, clamps = _supports(layout, config, width)
    length = dist(*panel.session.fold_state.bends[step.bend_id].axis_xyz)
    rows, shortfalls = {}, []
    for kind, allowed in zip(("punch", "die"), shortfall_limits()):
        row = rows[kind] = layout.active(kind)
        left, right = row[0].span[0], row[-1].span[1]
        missing = max(0., left-layout.origin+length/2, layout.origin+length/2-right)
        require(missing <= allowed+1e-6, f"{step.operation_id} · {kind} · {missing:g} mm > {allowed:g} mm")
        shortfalls.append(missing)
    active = rows["punch"][0]
    assembly = ToolAssembly(length, tuple(p.span for p in rows["punch"]),
                            tuple(p.span for p in rows["die"]), clamps, (0.,0.))
    envelope = _die_envelope(tools,tools[rows["die"][0]])
    return replace(panel.tooling_setup, punch=oriented_punch(tools[active], active.reverse),
                   die=tools[rows["die"][0]], tool_assembly=assembly, visible=True,
                   station_layout=BoundStation(layout, fixed, tuple(sources), tuple(shortfalls), envelope, tuple(tools.values())),
                   aligned=False, aligned_bend_id=None, active_bend_length_mm=length,
                   station_xm_mm=layout.origin, match_active_bend_length=False,
                   punch_section_offsets_xm=(), die_section_offsets_xm=(), virtual_segments=(),
                   length_override_mm=None, die_length_override_mm=None, preview_clamp_minimum=0,
                   station_unsupported=False)
