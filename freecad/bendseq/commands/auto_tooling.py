"""On-demand library selection for the fixed manual operation timeline."""
from collections import deque, OrderedDict
from copy import copy
from dataclasses import replace
from math import dist
from time import perf_counter

from ..core.kinematics2d.punch_orientation import oriented_punch, punch_angle, punch_label
from ..core.kinematics2d.flange_die_check import assess_flanges
from ..core.kinematics2d.mesh_sequence_screen import PanelGeometry, ScreenProfile, SheetSamples, screen_mesh_sequence, mesh_steps, run_inline
from ..core.kinematics2d.tooling_25d import ToolKind, ValidationStatus, ToolingSetup2D
from ..core.kinematics2d.verified_tool_spans import VerifiedSpanCache, verified_fixed_tool_spans
from ..core.kinematics2d.developer_debug_log import debug_event, is_debug_log_enabled
from ..ui.localization import tr, tr_message
from .tooling_rank import Trial, best_path, mounting_rank


def _narrow_size(tool, length, clamps):
    """Shortest stocked chain that fits entirely under a single fixed block."""
    from ..core.kinematics2d.virtual_segments import layout
    if not getattr(clamps, "centres_mm", ()) or length > getattr(clamps, "width_mm", 0):
        return None
    parts = layout(tool, length, punch=True)
    total = sum(row[0] for row in parts)
    return total if parts and length-1e-6 <= total <= clamps.width_mm else None


def _die_layouts(dies, inventory_by_id, length, limit):
    """Rank actual stock by coverage, then excess and number of joints."""
    from ..core.kinematics2d.segment_assembly_planner import _segment_combinations
    result = {}
    layouts = {}
    for die in dies:
        rows = inventory_by_id.get(die.tool_id)
        if not rows:
            continue
        quantities = {}
        for row in rows:
            size = row["length_mm"]
            quantities[size] = quantities.get(size, 0) + row["quantity"]
        key = tuple(sorted(quantities.items(), reverse=True))
        if key not in layouts:
            stock = [dict(length_mm=size, quantity=count) for size, count in key]
            combinations, _ = _segment_combinations(
                stock, length, key[0][0], shortfall_mm=2*limit,
                best_die_only=True, max_segments=512)
            counts = combinations[0][1] if combinations else ()
            layouts[key] = tuple((size, "", 0) for size, qty in counts for _ in range(qty))
        if layouts[key]:
            result[die.tool_id] = layouts[key]

    return _rank_die_layouts(dies, result, length), result


def _rank_die_layouts(dies, layouts, length):
    # Sorting is stable: the caller's currently preferred die breaks ties.
    def rank(die):
        parts = layouts.get(die.tool_id, ())
        total = sum(size for size, _, _ in parts)
        return not parts, total < length-1e-6, abs(total-length), len(parts)
    return sorted(dies, key=rank)


def _resources(stage):
    if not is_debug_log_enabled():
        return
    from ..core.kinematics2d.native_tool_loader import native_cache_stats
    from .process_memory import memory_sample
    debug_event("AUTO_TOOLING_RESOURCES", stage=stage, cache=native_cache_stats(),
                **memory_sample())


def _mountable(spans, clamps):
    """Check the actual loaded sections at fixed machine-X clamp centres."""
    from ..core.geometry_backend.io.clamp_validator import ClampConfig, PunchSegment
    from ..core.kinematics2d.segment_assembly_planner import _validate_clamps
    if not isinstance(clamps, ClampConfig) or not clamps.centres_mm:
        return True
    fixed = replace(clamps, repositionable=False, joints_must_be_on_clamps=True)
    return bool(_validate_clamps(tuple(PunchSegment(a, b) for a, b in spans), fixed))


def _neighbour_layouts(setup, neighbours, clamps, narrow):
    """Offer stocked lengths used on adjacent bends, never stretching stock.

    Rebuild as for FCStd restoration. Each variant still needs its own Mesh
    test. Preserve the shortest supported punch on a narrow bend.
    """
    from ..core.kinematics2d.virtual_segments import layout, stationed_punch
    from ..ui.operation_tooling import operation_setup
    upper, lower = setup.virtual_segments
    punch_size = setup.active_bend_length_mm
    die_size = setup.die_length_override_mm or punch_size
    seen = {(punch_size, die_size)}
    for required in sorted(set(neighbours)):
        p, d = punch_size, die_size
        if not narrow and upper and required > p + 1e-6:
            parts = stationed_punch(setup.punch, required, clamps)[1]
            if parts:
                p = sum(item[0] for item in parts)
        if lower and required > d + 1e-6:
            parts = layout(setup.die, required, punch=False)
            if parts:
                d = sum(item[0] for item in parts)
        for sizes in ((p, d), (p, die_size), (punch_size, d)):
            if sizes in seen:
                continue
            seen.add(sizes)
            try:
                trial = operation_setup(setup, setup.punch, setup.die, punch_size,
                                        sizes[0], clamps, die_length=sizes[1])
            except ValueError:
                continue
            if (not trial.station_unsupported and
                    all(abs(sum(item[0] for item in rows)-size) <= 1e-6
                        for rows, size in zip(trial.virtual_segments, sizes) if rows)):
                yield trial


def candidate_setup(base, punch, die, length, clamps=None, *, failure=None, planner=None, die_parts=None,
                    span_cache=None):
    same = all(getattr(base, kind) == tool for kind, tool in
               (("punch", punch), ("die", die)))
    setup = replace(base, punch=punch, die=die, active_bend_length_mm=length)
    if not same:
        setup.tool_assembly = None
        setup.punch_section_offsets_xm = setup.die_section_offsets_xm = ()
    if setup.match_active_bend_length:
        from ..core.kinematics2d.virtual_segments import layout, stationed_punch
        setup.station_xm_mm, upper, valid = stationed_punch(punch, length, clamps)
        # Do not compress a stock punch to the bend line for collision checks.
        if upper and getattr(clamps, "min_clamps_under_punch", None) == 1 and length <= clamps.width_mm:
            total = sum(part[0] for part in upper)
            if total > length + 1e-6:
                setup.active_bend_length_mm = setup.length_override_mm = total
                setup.die_length_override_mm = length
        lower = layout(die, length, punch=False) if die_parts is None else die_parts
        if lower:
            setup.die_length_override_mm = sum(size for size, _, _ in lower)
        setup.virtual_segments = (upper, lower)
        if clamps is not None and not setup.virtual_segments[0]:
            from ..core.kinematics2d.virtual_segments import inventory
            stock_state = inventory(punch)[0]
            if not valid or stock_state in ("LOADED", "INVALID"):
                if failure is not None:
                    failure["reason"] = "NO_SUPPORTED_PUNCH_LAYOUT"
                    if stock_state == "INVALID":
                        failure["cause"] = "INVALID"
                    elif stock_state == "LOADED" and not layout(punch, length, punch=True):
                        failure["cause"] = "PUNCH_STOCK"
                return None
    else:
        if clamps is not None and clamps.centres_mm and not setup.tool_assembly:
            from ..core.kinematics2d.segment_assembly_planner import read_inventory, plan_pair_for_bend
            from ..core.kinematics2d.tooling_assembly import ToolAssembly
            from ..user_data_migration import relocated_path
            stock = [read_inventory(relocated_path(t.source_file)) for t in (punch, die)]
            if all(stock):
                plan = (planner(*stock, length) if planner is not None else
                        plan_pair_for_bend(*stock, length, clamps, full_coverage=True))
                if plan["status"] != "ASSEMBLY_CANDIDATE_UNVERIFIED":
                    if plan["status"] == "ASSEMBLY_SEARCH_LIMIT":
                        raise ValueError(plan["status"])
                    if failure is not None:
                        failure.update(reason=plan["status"], stock=stock)
                    return None
                setup.set_tool_assembly(ToolAssembly.from_plan(plan))
        spans = verified_fixed_tool_spans(setup, cache=span_cache)
        if not setup.tool_assembly and getattr(clamps, "centres_mm", ()):
            from ..core.kinematics2d.virtual_segments import fixed_station
            lo, hi = spans.punch_span_xm
            shifted = fixed_station(setup, hi-lo, clamps)
            if shifted.station_unsupported:
                if failure is not None:
                    failure["reason"] = "NO_CLAMP_COMPATIBLE_ASSEMBLY"
                return None
            if shifted is not setup:
                setup = shifted
                spans = verified_fixed_tool_spans(setup, cache=span_cache)
        actual = getattr(spans, "punch_sections_xm", ()) or (spans.punch_span_xm,)
        if not _mountable(actual, clamps):
            if failure is not None:
                failure["reason"] = "NO_CLAMP_COMPATIBLE_ASSEMBLY"
            return None
        for kind, (low, high) in (("PUNCH", spans.punch_span_xm), ("DIE", spans.die_span_xm)):
            if low > setup.station_xm_mm-length/2+1e-6 or high < setup.station_xm_mm+length/2-1e-6:
                if failure is not None:
                    failure.update(reason=kind + "_COVERAGE", span_mm=(low, high))
                return None
    return setup


def _supported_stock_setups(base, punch, die, length, clamps, layout_cache):
    """Retry a virtual clamp rejection with real stock, never a stretched shift."""
    from ..core.geometry_backend.io.clamp_validator import ClampConfig
    from ..core.kinematics2d.segment_assembly_planner import (
        _segment_combinations, read_inventory, read_positions, supported_punch_spans,
    )
    from ..core.kinematics2d.tooling_assembly import ToolAssembly, clamp_spans_for_centres
    from ..user_data_migration import relocated_path

    if not isinstance(clamps, ClampConfig) or not clamps.centres_mm:
        return
    p_source, d_source = (getattr(tool, "source_file", None) for tool in (punch, die))
    if not all(path and str(path).lower().endswith(".fcstd") for path in (p_source, d_source)):
        return
    p_path, d_path = map(relocated_path, (p_source, d_source))
    key = p_path, length, clamps
    if key not in layout_cache:
        stock = {}
        # A cutout-only segment must not be used as if it were full-length.
        for row in read_positions(p_path):
            if not row.get("cutout_side"):
                n = row["length_mm"]
                stock[n] = stock.get(n, 0) + row["quantity"]
        rows = [dict(length_mm=n, quantity=q) for n, q in stock.items()]
        # Keep the actual blocks fixed. Solve locally at the closest clamp
        # and closest adjacent-clamp midpoint on each side of the press.
        centers = clamps.centres_mm
        midpoints = tuple((left + right) / 2 for left, right in zip(centers, centers[1:]))
        stations = {0.0}
        for values in (centers, midpoints):
            for sign in (-1, 1):
                nearby = min((x for x in values if sign*x > 1e-6), key=abs, default=None)
                if nearby is not None:
                    stations.add(nearby)
        # A translated, combined layout is not allowed to introduce unsupported sheet length.
        positions = []
        for x in sorted(stations, key=lambda x: (abs(x), x)):
            local = replace(clamps, positions_mm=tuple(c-x for c in centers), clamp_count=0)
            for spans in supported_punch_spans(rows, length, local):
                absolute = tuple((a+x, b+x) for a,b in spans)
                size = sum(b-a for a,b in spans)
                positions.append((round(size, 6), x, absolute))
        # Include handed short chains with their actual end allowances. Do not
        # infer relief for a plain stock layout or stretch the nominal lengths.
        relief = {}
        if length <= clamps.width_mm and clamps.min_clamps_under_punch == 1:
            from ..core.kinematics2d.virtual_segments import cutouts, layout, preview_spans
            for x in sorted(stations.intersection(centers)):
                local = replace(clamps, positions_mm=tuple(c-x for c in centers), clamp_count=0)
                parts = layout(punch, length, punch=True, clamps=local)
                total = sum(row[0] for row in parts)
                if parts and total <= clamps.width_mm and cutouts(parts):
                    spans = preview_spans(parts, total, x)
                    if not any(pos[2] == spans for pos in positions):
                        positions.append((round(total, 6), x, spans))
                        relief[spans] = cutouts(parts)
        layout_cache[key, "relief"] = relief

        def priority(entry):
            size, x, spans = entry
            centered = x in centers and abs(spans[0][0]+spans[-1][1]-2*x) < 1e-6
            return size, size <= clamps.width_mm and not centered, abs(x)
        layout_cache[key] = sorted(positions, key=priority)
    key_die = d_path, length, "die"
    if key_die not in layout_cache:
        stock = read_inventory(d_path)
        spans = []
        if stock:
            # Preserve the selected real die length, including one-piece dies
            # that are much longer than the local bend.
            solutions, _ = _segment_combinations(stock, length, max(r["length_mm"] for r in stock))
            if not solutions:
                return
            total, counts = solutions[0]
            if sum(qty for _, qty in counts) > 512:
                return
            cursor = -total / 2
            for size, qty in counts:
                for _ in range(qty):
                    spans.append((cursor, cursor + size))
                    cursor += size
        # A die without segment stock may still have sufficient native CAD.
        layout_cache[key_die] = tuple(spans)
    die_spans = layout_cache[key_die]
    clamp_spans = clamp_spans_for_centres(clamps.centres_mm, clamps.width_mm)
    for _, x, spans in layout_cache[key]:
        d_spans = die_spans
        if x and not d_spans:
            # Shift the full native die when there is no separate stock list.
            from ..core.kinematics2d.native_tool_loader import load_native_die
            from ..core.kinematics2d.verified_tool_spans import span_from_native_shape
            key_native = d_path, "die_native"
            if key_native not in layout_cache:
                layout_cache[key_native] = span_from_native_shape(load_native_die(d_path), "DIE")
            d_spans = (layout_cache[key_native],)
        d_spans = tuple((a+x, b+x) for a, b in d_spans)
        assembly = ToolAssembly(length, spans, d_spans, clamp_spans,
                                punch_cutouts_mm=layout_cache[key, "relief"].get(spans, (0., 0.)))
        setup = replace(base, punch=punch, die=die, active_bend_length_mm=length,
                        match_active_bend_length=False, virtual_segments=(), length_override_mm=None,
                        die_length_override_mm=None, punch_section_offsets_xm=(), die_section_offsets_xm=(),
                        station_xm_mm=x, tool_assembly=assembly)
        yield setup


def _native_stock_coverage(setup, length, limits=(0., 0.), *, span_cache=None):
    """Actual CAD working coverage; station allowance is per end, not total.

    Explicit stations were already validated against stock and clamps by the
    station compiler. Revalidate their measured active run against *current*
    limits before screening. Legacy automatic fixed-stock layouts still need
    full coverage. The complete native geometry is always collision screened.
    """
    from ..core.kinematics2d.tooling_assembly import end_shortfalls_mm
    native = verified_fixed_tool_spans(setup, cache=span_cache)
    station = getattr(setup, "station_layout", None)
    if station is not None:
        if abs(station.layout.origin-setup.station_xm_mm) > 1e-6:
            raise ValueError("Station origin changed")
        sections = (native.punch_sections_xm, native.die_sections_xm)
    else:
        sections = ((native.punch_span_xm,), (native.die_span_xm,))
        limits = (0., 0.)
    missing = tuple(end_shortfalls_mm(setup.station_xm_mm, length, row) for row in sections)
    allowed = tuple(float(limit) for limit in limits)
    if len(allowed) != 2 or any(not 0 <= limit < float("inf") for limit in allowed):
        raise ValueError("Invalid tooling shortfall limit")
    return {"required_mm": length, "shortfall_ends_mm": missing,
            "limit_per_side_mm": allowed,
            "covered": all(max(ends) <= limit + 1e-6 for ends,limit in zip(missing, allowed))}


def _stock_covers_bend(setup, length, limits=(0., 0.), *, span_cache=None):
    if getattr(setup, "station_layout", None) is not None:
        return _native_stock_coverage(setup, length, limits, span_cache=span_cache)["covered"]
    # Preserve the strict legacy fixed-stock check and restoration contract.
    native = verified_fixed_tool_spans(setup, cache=span_cache)
    x = setup.station_xm_mm
    return all(lo <= x-length/2+1e-6 and hi >= x+length/2-1e-6
               for lo,hi in (native.punch_span_xm,native.die_span_xm))


def _end_targets(findings, length, station=0.):
    """Rank centred spans by the inner edge of a one-sided overlap."""
    targets = {}
    for hit in findings:
        kind = hit.get("tool")
        box = hit.get("overlap_bbox_xyz_mm") or {}
        lo, hi = box.get("xmin"), box.get("xmax")
        if kind not in ("punch", "die") or lo is None or hi is None or lo <= station <= hi:
            continue
        span = 2 * min(abs(lo-station), abs(hi-station))
        if 0 < span < length:
            targets[kind] = min(span, targets.get(kind, length))
    return targets


def _shorter_setups(setup, length, limits, clamps, targets=None):
    """Centred stock only. Every returned combination still needs a full screen."""
    from ..core.kinematics2d.segment_assembly_planner import read_inventory, _segment_combinations
    from ..core.kinematics2d.virtual_segments import layout
    from ..user_data_migration import relocated_path

    options = []
    stations = {setup.length_override_mm or length: setup.station_xm_mm}
    original = (setup.length_override_mm or length, setup.die_length_override_mm or length)
    for index, (tool, limit) in enumerate(zip((setup.punch, setup.die), limits)):
        sizes = [(original[index], setup.virtual_segments[index])]
        options.append(sizes)
        kind = "die" if index else "punch"
        def log_sizes(reason):
            debug_event("AUTO_TOOLING_LENGTH_OPTIONS", kind=kind, tool=tool.tool_id,
                        reason=reason, limit_per_side_mm=limit, bend_mm=length,
                        target_span_mm=(targets or {}).get(kind),
                        available_mm=[size for size, _ in sizes[1:]])
        if limit <= 0 or not getattr(tool, "source_file", None):
            log_sizes("DISABLED" if limit <= 0 else "NO_SOURCE")
            continue
        if index == 0 and not getattr(clamps, "centres_mm", ()):
            log_sizes("NO_CLAMPS")
            continue
        stock = read_inventory(relocated_path(tool.source_file))
        combos, limited = _segment_combinations(stock, length, 0, shortfall_mm=2*limit)
        if limited:
            debug_event("AUTO_TOOLING_SHORT_SEARCH_LIMIT", tool=tool.tool_id)
            if index:
                continue
            from ..core.kinematics2d.horn_punch import paired_sizes
            sizes_to_check = paired_sizes(tool, length, limit)
        else:
            sizes_to_check = sorted({size for size, _ in combos}, reverse=True)
        for size in sizes_to_check:
            if not 0 < size < length - 1e-6 or (length-size)/2 > limit:
                continue
            from ..core.kinematics2d.virtual_segments import stationed_punch
            if index == 0:
                station, parts, valid = stationed_punch(tool, size, clamps)
                if not valid:
                    continue
                stations[size] = station
            else:
                parts = layout(tool, size, punch=False)
            if size != original[index] and parts and abs(sum(part[0] for part in parts)-size) <= 1e-6:
                sizes.append((size, parts))
        log_sizes("AVAILABLE" if len(sizes) > 1 else "NO_SUPPORTED_STOCK_IN_RANGE")
    # Keep every fallback. A bounding box is only a hint, never a clearance test.
    for kind, sizes in zip(("punch", "die"), options):
        target = (targets or {}).get(kind)
        if target:
            sizes.sort(key=lambda item: (item[0] >= target, -item[0]))
    # Try a real pair of horns before sacrificing more working length.
    from ..core.kinematics2d.virtual_segments import cutouts
    options[0].sort(key=lambda entry: not all(cutouts(entry[1]) or (0, 0)))
    for punch, upper in options[0]:
        for die, lower in options[1]:
            if (punch, die) == original:
                continue
            yield replace(setup, active_bend_length_mm=punch, station_xm_mm=stations[punch],
                          length_override_mm=punch if punch != length else None,
                          die_length_override_mm=die, virtual_segments=(upper, lower))


def _relief_rank(setup, length):
    from ..core.kinematics2d.virtual_segments import cutouts
    parts = setup.virtual_segments
    ends = cutouts(parts[0]) if parts else None
    return (not all(ends or (0, 0)), abs((setup.length_override_mm or length)-length))


def _shortfalls(setup, length):
    station = getattr(setup, "station_layout", None)
    if station is not None:
        from ..core.kinematics2d.tooling_assembly import end_shortfalls_mm
        return tuple(max(end_shortfalls_mm(setup.station_xm_mm, length,
                         tuple(p.span for p in station.layout.active(kind))))
                     for kind in ("punch", "die"))
    punch = setup.length_override_mm or length
    die = setup.die_length_override_mm or punch
    return tuple(max(0., (length-size)/2) for size in (punch, die))


def _approach_die_key(setup, length, reverse):
    """Same mounted lower CAD and sheet origin within one unloaded operation."""
    virtual = setup.match_active_bend_length
    size = (setup.die_length_override_mm or setup.length_override_mm or length) if virtual else None
    return (reverse, setup.die.tool_id, getattr(setup.die, "source_file", None),
            setup.station_xm_mm, size, setup.die_section_spans_xm, setup.die_section_offsets_xm,
            getattr(setup, "station_layout", None))


def _initial_die_hit(report, op, bend, threshold):
    # Only the unformed loading pose is independent of punch kinematics.
    # Never infer clearance, or extrapolate a conditional or later hit.
    return any(hit.get("operation") == op and hit.get("bend") == bend
               and hit.get("tool") == "die" and hit.get("phase") == "APPROACH"
               and hit.get("fraction") == 0 and hit.get("angle_deg") == 0
               and hit.get("sampled_machine_pose") and not hit.get("conditional")
               and hit.get("occ_overlap_volume_mm3", 0.) > threshold
               for hit in report["findings"])


class _CandidateScreens:
    """Complete evidence for the *same* setup, local to one operation only.

    A compact index is not the identity: compare all setup fields before
    reuse. Never store timeouts, an unresolved test or unassigned tooling.
    Keep just the evidence the chooser consumes, not full motion samples.
    """

    def __init__(self):
        self.rows = OrderedDict()

    @staticmethod
    def _index(setup, reverse):
        return (reverse, setup.punch.tool_id, setup.die.tool_id, punch_angle(setup.punch),
                setup.match_active_bend_length, setup.station_xm_mm,
                setup.length_override_mm, setup.die_length_override_mm,
                tuple(tuple(tuple(row) for row in parts) for parts in setup.virtual_segments),
                setup.punch_section_spans_xm, setup.die_section_spans_xm,
                setup.punch_section_offsets_xm, setup.die_section_offsets_xm)

    def get(self, setup, reverse):
        key = self._index(setup, reverse)
        row = self.rows.get(key)
        if row is not None and row[0] == setup:
            self.rows.move_to_end(key)
            return row[1]
        return None

    def remember(self, setup, reverse, op, report):
        if (not report.get("samples") or report.get("unresolved") or report.get("unassigned")
                or (report.get("reason") != "FIRST_CONFIRMED_COLLISION"
                    and (report.get("pending") or report.get("reason") or op not in report.get("completed", ())))
                or (report.get("reason") == "FIRST_CONFIRMED_COLLISION" and not report.get("findings"))):
            return
        # A dense interference report is already represented by its original
        # outcome in the chooser; do not keep another large result in RAM.
        if len(report.get("findings", ())) + len(report.get("conditional_findings", ())) > 16:
            return
        key = self._index(setup, reverse)
        self.rows[key] = (copy(setup), {name: report[name] for name in (
            "samples", "pending", "unresolved", "unassigned", "findings",
            "conditional_findings", "reason", "model_span_mm", "transfer_rotations", "loading_reach",
        ) if name in report})
        self.rows.move_to_end(key)
        if len(self.rows) > 32:
            self.rows.popitem(last=False)


def _known_die_rejection(report, op, bend, threshold):
    """Keep only exact lower-tool overlap at the unchanged zero-angle pose."""
    hits = [hit for hit in report["findings"]
            if _initial_die_hit({"findings": (hit,)}, op, bend, threshold)]
    # Other tools' results cannot be transferred to a different candidate.
    return dict(reason="FIRST_CONFIRMED_COLLISION", samples=1, findings=hits,
                conditional_findings=[], pending=[op], unresolved=[], unassigned=[])


def select_tools(*args, **kwargs):
    return run_inline(_selection_steps(*args, **kwargs))


def _minimize_changes(steps, choices):
    """Fixed-loading callers can rank screened tooling with the same planner."""
    rows = {op: [Trial(setup) for setup in tools] for op, tools in choices.items()}
    return {op: trial.setup for op, trial in best_path(steps, rows).items()}


def _selection_steps(session, cycle, steps, tools, budget, overlap, progress, clamps=None, *, previews=None, alternatives=None, rejected=None, stock_failures=None, reasons=None, pinned=None, clamp_previews=None, background=False, limits=(0., 0.),
                     selected_orientations=None, locked_orientations=(), gauge=None, metrics=None, weights=None,
                     search_base=None, deadline=None):
    run_start = perf_counter()
    totals = {}
    _resources("start")
    debug_event("AUTO_TOOLING_LIMITS", punch_per_side_mm=limits[0], die_per_side_mm=limits[1],
                clamp_centres_mm=getattr(clamps, "centres_mm", ()))
    valid = [t for t in tools if t.validation_status != ValidationStatus.INVALID]
    punches = [t for t in valid if t.kind == ToolKind.PUNCH]
    dies = [t for t in valid if t.kind == ToolKind.DIE]
    assessments = {d.tool_id: assess_flanges(session, d) for d in dies}
    short = {key: dict(data["short_bends"]) for key, data in assessments.items()}
    chosen, blocked, incomplete = {}, [], {}
    choices, lengths = {}, {}
    base = search_base if search_base is not None else getattr(cycle, "manual_tooling", cycle.tooling)
    panel_geometry = PanelGeometry.for_session(session)
    planner = None
    if clamps is not None and not base.match_active_bend_length:
        from ..core.kinematics2d.segment_assembly_planner import selection_planner
        planner = selection_planner(clamps)
    preferred = base
    layout_cache = {}
    span_cache = VerifiedSpanCache()
    if is_debug_log_enabled():
        debug_event("AUTO_TOOLING_LIBRARY", punches=[p.tool_id for p in punches],
                    dies=[d.tool_id for d in dies])
    steps = tuple(steps)
    simple_sequence = (not getattr(getattr(session, "controller", None), "has_stages", False)
                       and len({step.bend_id for step in steps}) == len(steps))
    bend_lengths = [dist(*session.fold_state.bends[s.bend_id].axis_xyz) for s in steps]
    from ..core.kinematics2d.virtual_segments import inventory
    die_stock = {}
    die_cache = OrderedDict()
    narrow_cache = {}
    if base.match_active_bend_length:
        for die in dies:
            state, _, rows = inventory(die)
            if rows or state == "INVALID":
                die_stock[die.tool_id] = rows
    configured_clamps = clamps
    for index, step in enumerate(steps):
        clamps = configured_clamps
        preview_minimum = 0
        op = step.operation_id
        # The GUI budget applies to the whole independent search, not to
        # every candidate. Allocate the remaining time fairly so one bend
        # cannot consume all available time before later bends are visited.
        now = perf_counter()
        if deadline is not None and now >= deadline:
            incomplete[op] = tr("auto_tooling_timeout")
            continue
        op_deadline = None if deadline is None else now + (deadline-now)/(len(steps)-index)
        def timed_out():
            return op_deadline is not None and perf_counter() >= op_deadline
        sheet_samples = SheetSamples()
        blocked_dies = {}
        screens = _CandidateScreens()
        # The same mounted stock is queued for the opposite sheet loading.
        # Its verified machine-X extents do not depend on sheet orientation.
        coverage_cache = OrderedDict()
        pruned = reused_screens = 0
        length = bend_lengths[index]
        if base.match_active_bend_length:
            from ..core.kinematics2d.native_tool_loader import prioritize_native_lengths
            upcoming = []
            for i, future in enumerate(steps[index:index + 12], index):
                assigned = (pinned or {}).get(future.operation_id, base)
                if assigned.match_active_bend_length:
                    upcoming.append(getattr(assigned, "length_override_mm", None) or
                                    bend_lengths[i])
            prioritize_native_lengths(upcoming)
        # Keep the die if possible, then prefer the last successful punch.
        dies.sort(key=lambda d: d.tool_id != getattr(preferred.die, "tool_id", None))
        punches.sort(key=lambda p: p.tool_id != getattr(preferred.punch, "tool_id", None))
        error = None
        lengths[op] = length
        original = getattr(cycle, "loading_orientation_by_bend", {})
        initial = bool(original.get(op, original.get(step.bend_id, False)))
        explore = selected_orientations is not None and op not in (pinned or {}) and op not in locked_orientations
        reverse = initial
        cycles = {initial: cycle}
        if explore:
            alternate = copy(cycle)
            alternate.loading_orientation_by_bend = {**original, op: not initial}
            cycles[not initial] = alternate
        conditional_example = None
        example = None
        rejection_kinds = set()
        def record(punch, die, result, detail="", *, findings=()):
            if reasons is not None and isinstance(detail, dict):
                from ..ui.operation_checks import failure_text
                message = failure_text(result, length, detail)
                if message:
                    reasons.setdefault(op, {})[message] = None
            if reasons is not None and result == "NATIVE_STOCK_COVERAGE" and not isinstance(detail, dict):
                reasons.setdefault(op, {})[tr("stock_for_length_missing", length=length)] = None
            if reasons is not None and findings:
                from ..ui.operation_checks import verdict
                # The 3D preview remains tied to the initial loading. Report
                # alternate-axis rejection evidence separately, at most one
                # example for each direction, collision class, tool and phase.
                for hit in findings:
                    kind = (reverse, result, hit.get("tool"), hit.get("phase"))
                    if kind in rejection_kinds:
                        continue
                    rejection_kinds.add(kind)
                    evidence = verdict((hit,))[1]
                    prefix = f"{punch.tool_id} / {die.tool_id} · {tr('part_rotation')} {180 if reverse else 0}°"
                    reasons.setdefault(op, {})[f"{prefix} · {evidence}"] = None
            elapsed = perf_counter() - started
            extra = {}
            if profile is not None:
                stages = dict(profile.seconds, setup=setup_seconds)
                stages["other"] = max(0., elapsed - sum(stages.values()))
                for name, seconds in stages.items():
                    totals[name] = totals.get(name, 0.) + seconds
                extra["stage_seconds"] = stages
            debug_event("AUTO_TOOLING_TRIAL", operation=op, reverse_axis=reverse, punch=punch.tool_id,
                        die=die.tool_id, punch_angle_deg=punch_angle(punch), result=result, detail=detail,
                        elapsed_seconds=elapsed, **extra)

        fixed = (pinned or {}).get(op)
        if fixed is not None and (fixed.punch is None or fixed.die is None):
            debug_event("AUTO_TOOLING_SCOPE", operation=op, pinned=True,
                        candidate_pairs=0, reason="MANUAL_TOOLING_UNAVAILABLE")
            incomplete[op] = tr("select_a_punch_and_die_first")
            continue
        debug_event("AUTO_TOOLING_SCOPE", operation=op, pinned=bool(fixed),
                    candidate_pairs=1 if fixed else len(dies)*len(punches))
        if not fixed and reasons is not None and (not dies or not punches):
            for kind, available in (("punch", punches), ("die", dies)):
                if not available:
                    reasons.setdefault(op, {})[tr(kind) + " · " + tr("auto_tooling_failed")] = None
        # Tier 1: the established local flat-flange/V-opening rule is
        # independent of punch, station and loading. Never solve stock for
        # such a die, but always screen an explicitly pinned pair.
        eligible_dies = []
        if fixed is None:
            for die in dies:
                if step.bend_id not in short[die.tool_id]:
                    eligible_dies.append(die)
                    continue
                if reasons is not None:
                    data = assessments[die.tool_id]
                    msg = tr("flange_below_die_opening", bend=step.bend_id,
                             flange=short[die.tool_id][step.bend_id], opening=data["opening_mm"],
                             minimum=data["nominal_min_flange_mm"])
                    reasons.setdefault(op, {})[f"{die.tool_id} · {msg}"] = None
                debug_event("AUTO_TOOLING_SHORT_FLANGE", operation=op, die=die.tool_id)
            debug_event("AUTO_TOOLING_PREFILTER", operation=op, tier="FLANGE_V_SUPPORT",
                        accepted=len(eligible_dies), rejected=len(dies)-len(eligible_dies))
            if not eligible_dies or not punches:
                blocked.append(op)
                continue
        narrow = {}
        if not fixed and not base.tool_assembly and getattr(clamps, "centres_mm", ()):
            for tool in punches:
                try:
                    stock_key = (id(tool), length, getattr(clamps, "width_mm", 0))
                    if stock_key not in narrow_cache:
                        narrow_cache[stock_key] = _narrow_size(tool, length, clamps)
                    size = narrow_cache[stock_key]
                except (OSError, ValueError, TypeError):
                    continue  # Let candidate_setup report the inventory error.
                if size is not None:
                    narrow[tool.tool_id] = size
        if narrow and clamps.min_clamps_under_punch > 1:
            # Keep legitimate two-block layouts when the shortest chain already
            # has enough overlap. Never bridge the gap by silently upsizing it.
            size = min(narrow.values())
            supporting = sum(abs(x) < (size+clamps.width_mm)/2 - 1e-6 for x in clamps.centres_mm)
            if supporting >= clamps.min_clamps_under_punch:
                narrow.clear()
            else:
                if reasons is not None:
                    msg = (f"{tr('punch')} {size:g} {tr('unit_mm')} · "
                           f"{tr('no_punch_supported_by_the_specified_clamps')} "
                           f"{tr('minimum_clamps_under_a_segment')} {clamps.min_clamps_under_punch}")
                    reasons.setdefault(op, {})[msg] = None
                debug_event("AUTO_TOOLING_CLAMP_MINIMUM", operation=op, punch_mm=size,
                            minimum=clamps.min_clamps_under_punch)
                if clamp_previews is None or not base.match_active_bend_length:
                    blocked.append(op)
                    continue
                preview_minimum = clamps.min_clamps_under_punch
                clamps = replace(clamps, min_clamps_under_punch=1)
        candidates = punches
        if narrow:
            shortest = min(narrow.values())
            candidates = [p for p in punches if narrow.get(p.tool_id, float("inf")) <= shortest+1e-6]
        ordered_dies, lower_by_id = eligible_dies, {}
        if die_stock and not fixed:
            # Tier 2: solve actual inventory only for compatible dies and
            # retain stable preference order within equivalent layouts.
            key = length, frozenset(d.tool_id for d in eligible_dies)
            if key not in die_cache:
                _, die_cache[key] = _die_layouts(eligible_dies, die_stock, length, limits[1])
                if len(die_cache) > 32:
                    die_cache.popitem(last=False)
            die_cache.move_to_end(key)
            lower_by_id = die_cache[key]
            ordered_dies = _rank_die_layouts(eligible_dies, lower_by_id, length)
        # Try normal pairs across all dies first. Exhaust the approved short
        # stock window before enumerating much longer shifted assemblies.
        neighbours = [bend_lengths[i] for i in (index-1, index+1)
                      if 0 <= i < len(steps) and bend_lengths[i] > length + 1e-6]
        pending_stock = {}
        eligible = (fixed.die,) if fixed else ordered_dies
        for phase, die in ((r, d) for r in ("normal", "short", "shift") for d in eligible):
            if timed_out():
                error=tr("auto_tooling_timeout")
                break
            retrying = phase != "normal"
            if retrying and die.tool_id not in pending_stock:
                continue
            if not fixed and die.tool_id in die_stock and die.tool_id not in lower_by_id:
                if reasons is not None:
                    msg = f"{die.tool_id} · " + tr("stock_for_length_missing", length=length)
                    reasons.setdefault(op, {})[msg] = None
                debug_event("AUTO_TOOLING_DIE_STOCK_MISSING", operation=op, die=die.tool_id, length_mm=length)
                continue
            if retrying:
                supported_stock, shorter = pending_stock[die.tool_id]
                retry_queue = shorter if phase == "short" else supported_stock
                queue = deque()
            else:
                # Manual assignments always have exactly one trial.
                queue = deque([(fixed.punch, fixed, False, initial)]) if fixed else deque(
                    (tool, None, hasattr(tool, "punch_reversed"), initial) for tool in candidates)
                supported_stock, shorter = deque(), deque()
                pending_stock[die.tool_id] = supported_stock, shorter
                retry_queue = ()
            while queue or retry_queue:
                if timed_out():
                    error=tr("auto_tooling_timeout")
                    break
                from_fallback = not queue
                if not queue:
                    if op in chosen:
                        if narrow and not base.match_active_bend_length:
                            # Native narrow bends have no regular centred setup.
                            if any(t.setup.die.tool_id == die.tool_id for t in choices[op]):
                                break
                        elif mounting_rank(chosen[op], length) == (0, 0., 0):
                            break
                        elif phase == "short" and (not any(_shortfalls(chosen[op], length))
                                                   or selected_orientations is None):
                            break
                        elif phase == "shift" and _shortfalls(chosen[op], length)[0] > 0:
                            # A tested, supported stock punch within tolerance
                            # takes precedence over an oversized fallback.
                            break
                    tool, variants, retry = retry_queue[0]
                    try:
                        variant = next(variants)
                        if (op in chosen and phase == "short" and
                                mounting_rank(variant, length) > mounting_rank(chosen[op], length)):
                            continue
                        queue.append((tool, variant, retry, initial))
                    except StopIteration:
                        retry_queue.popleft()
                        continue
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        error = str(exc)
                        retry_queue.popleft()
                        continue
                punch, prepared, can_reverse, reverse = queue.popleft()
                # Primary trials seed other lengths and stations. Skip only
                # prepared retries, preserving both sheet orientations.
                if (prepared is not None and blocked_dies and
                        _approach_die_key(prepared, length, reverse) in blocked_dies):
                    if from_fallback and explore and reverse == initial:
                        queue.appendleft((punch, prepared, can_reverse, not initial))
                    pruned += 1
                    continue
                profile = ScreenProfile() if is_debug_log_enabled() else None
                setup_seconds = 0.
                started = perf_counter()
                source = punch
                if prepared is None and can_reverse and punch.tool_id == getattr(preferred.punch, "tool_id", None):
                    punch = oriented_punch(source, bool(getattr(preferred.punch, "punch_reversed", False)))
                progress(index, op, punch, die)
                if background:
                    yield None
                try:
                    failure = {"required_mm": length}
                    if prepared is None and narrow and not base.match_active_bend_length:
                        supported_stock.append((punch, _supported_stock_setups(
                            base, punch, die, length, clamps, layout_cache), can_reverse))
                        continue
                    setup_start = perf_counter()
                    try:
                        setup = prepared or candidate_setup(base, source, die, length, clamps,
                                                         failure=failure, planner=planner, die_parts=lower_by_id.get(die.tool_id),
                                                         span_cache=span_cache)
                    finally:
                        setup_seconds = perf_counter() - setup_start
                    if setup is not None and source is not punch:
                        setup = replace(setup, punch=punch)
                    if setup is None:
                        clamp_rejected = (not fixed and prepared is None and base.match_active_bend_length
                                          and failure.get("reason") == "NO_SUPPORTED_PUNCH_LAYOUT")
                        if (not fixed and prepared is None and failure.get("reason") in {
                                "NO_SUPPORTED_PUNCH_LAYOUT", "NO_CLAMP_COMPATIBLE_ASSEMBLY",
                                "NO_INVENTORY_COMBINATION", "PUNCH_COVERAGE", "DIE_COVERAGE",
                        }):
                            supported_stock.append((punch, _supported_stock_setups(
                                base, punch, die, length, clamps, layout_cache), can_reverse))
                        if clamp_rejected and limits[0] > 0:
                            from ..core.kinematics2d.virtual_segments import layout
                            seed = replace(base, punch=punch, die=die, tool_assembly=None,
                                           punch_section_offsets_xm=(), die_section_offsets_xm=(),
                                           die_length_override_mm=sum(row[0] for row in lower_by_id.get(die.tool_id, ())) or length,
                                           virtual_segments=((), lower_by_id.get(die.tool_id) or layout(die, length, punch=False)))
                            variants = _shorter_setups(seed, length, (limits[0], 0), clamps)
                            shorter.append((punch, variants, can_reverse))
                        record(punch, die, failure["reason"], failure)
                        if stock_failures is not None:
                            stock_failures[op] = length
                        continue
                    if (prepared is None and selected_orientations is not None
                            and setup.match_active_bend_length and not preview_minimum):
                        # A virtual stock suggestion can be longer than the bend.
                        # Screen the real overhang, including the actual die length.
                        upper, lower = setup.virtual_segments
                        total = sum(part[0] for part in upper)
                        if total > length + 1e-6 and setup.length_override_mm != total:
                            from ..ui.operation_tooling import operation_setup
                            setup = operation_setup(setup, punch, die, length, total, clamps,
                                                    die_length=setup.die_length_override_mm or length)
                        if neighbours and (upper or lower):
                            for extra in _neighbour_layouts(setup, neighbours, clamps, narrow):
                                queue.append((punch, extra, can_reverse, initial))
                                if explore:
                                    queue.append((punch, extra, can_reverse, not initial))
                    if preview_minimum:
                        if not setup.match_active_bend_length or setup.station_xm_mm not in clamps.centres_mm:
                            continue
                        setup = replace(setup, station_unsupported=True, preview_clamp_minimum=preview_minimum)
                    if narrow:
                        spans = setup.punch_section_spans_xm
                        actual = (spans[-1][1]-spans[0][0] if spans else
                                  setup.length_override_mm or length)
                        if actual > narrow[source.tool_id] + 1e-6:
                            continue
                        if spans and (setup.station_xm_mm not in clamps.centres_mm or
                                      abs(setup.tool_assembly.punch_center_xm-setup.station_xm_mm) > 1e-6):
                            continue
                    # For a single fixed loading without a stop, equal-quality
                    # dies cannot save a changeover. On a timeline any die can.
                    if (len(steps) == 1 and gauge is None and op in chosen
                            and setup.die.tool_id != chosen[op].die.tool_id
                            and mounting_rank(setup, length) >= mounting_rank(chosen[op], length)):
                        record(punch, die, "SKIPPED_LOWER_RANK")
                        continue
                    if setup.station_unsupported and not setup.preview_clamp_minimum and not fixed:
                        record(punch, die, "NO_SUPPORTED_PUNCH_LAYOUT", failure)
                        continue
                    if (not fixed and setup.match_active_bend_length and not setup.preview_clamp_minimum
                            and (not setup.virtual_segments or not setup.virtual_segments[0])):
                        x, half = setup.station_xm_mm, (setup.length_override_mm or length)/2
                        if not _mountable(((x-half, x+half),), clamps):
                            record(punch, die, "NO_SUPPORTED_PUNCH_LAYOUT", failure)
                            continue
                    if (getattr(setup, "station_layout", None) is not None or
                            getattr(setup.tool_assembly, "punch_cutouts_mm", None) is not None):
                        key = id(setup)
                        cached = coverage_cache.get(key)
                        if cached is None or cached[0] is not setup:
                            if getattr(setup, "station_layout", None) is not None:
                                detail = _native_stock_coverage(setup, length, limits, span_cache=span_cache)
                                covered = detail["covered"]
                            else:
                                covered, detail = _stock_covers_bend(setup, length, span_cache=span_cache), length
                            coverage_cache[key] = (setup, covered, detail)
                            if len(coverage_cache) > 32:
                                coverage_cache.popitem(last=False)
                        else:
                            _, covered, detail = cached
                            coverage_cache.move_to_end(key)
                        if not covered:
                            record(punch, die, "NATIVE_STOCK_COVERAGE", detail)
                            continue
                    if explore and reverse == initial and (prepared is None or from_fallback):
                        queue.appendleft((punch, setup, can_reverse, not initial))
                    debug_event("AUTO_TOOLING_SEGMENTS", operation=op, length_mm=length,
                                punch=punch.tool_id, die=die.tool_id, segments=setup.virtual_segments,
                                station_xm_mm=setup.station_xm_mm,
                                punch_spans_xm=setup.punch_section_spans_xm,
                                die_spans_xm=setup.die_section_spans_xm)
                    screen = mesh_steps if background else screen_mesh_sequence
                    if profile is not None:
                        previous_hits = sheet_samples.hits
                        previous_skips = sheet_samples.skips.copy()
                        previous_crossings = sheet_samples.crossing_hits
                        previous_occ = sheet_samples.occ_calls, sheet_samples.occ_hits.copy(), sheet_samples.occ_seconds
                    # Tier 3: reuse an *exact* proof for identical input or
                    # the independently confirmed lower-tool obstruction at
                    # the zero-angle approach. Primary entries still seed
                    # every applicable shorter/shifted assembly below.
                    die_proof = (blocked_dies.get(_approach_die_key(setup, length, reverse))
                                 if not fixed and prepared is None and blocked_dies else None)
                    reused = None if fixed else screens.get(setup, reverse)
                    if reused is not None:
                        report = reused
                        reused_screens += 1
                    elif die_proof is not None:
                        report = die_proof
                        pruned += 1
                    else:
                        # Tier 4: numeric broad phase + native Mesh/OCC.
                        if timed_out():
                            error=tr("auto_tooling_timeout")
                            break
                        remaining = budget if op_deadline is None else min(budget,max(.001,op_deadline-perf_counter()))
                        report = screen(
                            session, cycles[reverse], (op,), start_index=index, operation_tools={op: setup},
                            budget_seconds=remaining, min_overlap_mm3=overlap, panel_geometry=panel_geometry,
                            sheet_samples=sheet_samples, profile=profile, virtual_clamps=clamps,
                            stop_on_collision=fixed is None)
                        if background:
                            report = yield from report
                        if fixed is None:
                            screens.remember(setup, reverse, op, report)
                except Exception as exc:
                    error = tr_message(exc) or type(exc).__name__
                    record(punch, die, "ERROR", error)
                    continue
                rejected_early = (fixed is None and report.get("reason") == "FIRST_CONFIRMED_COLLISION"
                                  and bool(report["findings"]) and not report["unresolved"])
                if profile is not None:
                    debug_event("AUTO_TOOLING_SCREEN", operation=op, reverse_axis=reverse, punch=punch.tool_id,
                                die=die.tool_id, punch_angle_deg=punch_angle(punch), samples=report["samples"],
                                rejected_early=rejected_early, reused_candidate=reused is not None,
                                reused_confirmed_die=die_proof is not None,
                                model_span_mm=report.get("model_span_mm", {}),
                                shortfall_per_side_mm=_shortfalls(setup, length),
                                reused_mesh_crossings=sheet_samples.crossing_hits - previous_crossings,
                                reused_sheet_poses=sheet_samples.hits - previous_hits,
                                reused_clear_die_samples=sheet_samples.skips["die"] - previous_skips["die"],
                                reused_clear_punch_samples=sheet_samples.skips["punch"] - previous_skips["punch"],
                                occ_calls=sheet_samples.occ_calls - previous_occ[0],
                                reused_die_volumes=sheet_samples.occ_hits["die"] - previous_occ[1]["die"],
                                reused_punch_volumes=sheet_samples.occ_hits["punch"] - previous_occ[1]["punch"],
                                occ_seconds=sheet_samples.occ_seconds - previous_occ[2],
                                reason=report.get("reason"), unresolved=report["unresolved"],
                                findings=report["findings"],
                                conditional_findings=report["conditional_findings"])
                if reverse == initial and die_proof is None and (previews is not None or rejected is not None):
                    # Keep one coherent tool pose per operation, preferring
                    # confirmed interference to conditional end-zone overlap.
                    hits = tuple(report["findings"]) + tuple(
                        dict(hit, conditional=True) for hit in report["conditional_findings"])
                    if hits and (example is None or
                                 (example[1][0].get("conditional") and report["findings"])):
                        example = (setup, hits)
                if ((report["pending"] and not rejected_early) or report["unresolved"] or report.get("unassigned")
                        or not report["samples"]):
                    unresolved = next((h["reason"] for h in report["unresolved"]
                                       if isinstance(h, dict) and h.get("reason")), "")
                    error = (tr("auto_tooling_timeout") if report["reason"] == "TIME_BUDGET"
                             else tr_message(unresolved or report["reason"]) or tr("the_check_is_incomplete"))
                    record(punch, die, "INCOMPLETE", error)
                    continue
                if (die_proof is None and rejected_early and simple_sequence and len(blocked_dies) < 128
                        and _initial_die_hit(report, op, step.bend_id, overlap)):
                    blocked_dies[_approach_die_key(setup, length, reverse)] = _known_die_rejection(
                        report, op, step.bend_id, overlap)
                if report["findings"] or report["conditional_findings"]:
                    if (reverse == initial and not report["findings"]
                            and (rejected is not None or (previews is not None and
                                 setup.virtual_segments and any(row[1] for row in setup.virtual_segments[0])))):
                        if (conditional_example is None or _relief_rank(setup, length)
                                < _relief_rank(conditional_example[0], length)):
                            conditional_example = (setup, hits)
                    if (not fixed and prepared is None and setup.match_active_bend_length
                            and any(limits) and op not in chosen):
                        targets = _end_targets(list(report["findings"]) + list(report["conditional_findings"]),
                                               length, setup.station_xm_mm)
                        debug_event("AUTO_TOOLING_LENGTH_RETRY", operation=op, punch=punch.tool_id,
                                    die=die.tool_id, target_span_mm=targets)
                        shorter.append((punch, _shorter_setups(setup, length, limits, clamps, targets), can_reverse))
                    if (not fixed and prepared is None and clamps is not None
                            and not preview_minimum and op not in chosen and setup.match_active_bend_length):
                        supported_stock.append((punch, _supported_stock_setups(
                            base, punch, die, length, clamps, layout_cache), can_reverse))
                    if can_reverse:
                        flipped = oriented_punch(punch, not punch.punch_reversed)
                        queue.appendleft((flipped, replace(setup, punch=flipped), False, reverse))
                    findings = ()
                    if reasons is not None:
                        findings = tuple(report["findings"]) + tuple(
                            dict(hit, conditional=True) for hit in report["conditional_findings"])
                    record(punch, die, "COLLISION" if report["findings"] else "CONDITIONAL", findings=findings)
                    continue
                record(punch, die, "CLEAR")
                if can_reverse and selected_orientations is not None and len(steps) > 1:
                    flipped = oriented_punch(punch, not punch.punch_reversed)
                    queue.appendleft((flipped, replace(setup, punch=flipped), False, reverse))
                score = (0, 0, 0., 0.)
                if gauge is not None:
                    try:
                        score = gauge(index, setup, reverse)
                    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError) as exc:
                        score = (1, 0, 0., 0.)
                        debug_event("AUTO_TOOLING_GAUGE_UNAVAILABLE", operation=op, detail=str(exc))
                rotations = report.get("transfer_rotations", {}).get(op, ())
                trial = Trial(setup, reverse, rotations, score, reverse != initial,
                              report.get("loading_reach", {}).get(op, (None, None)), length)
                choices.setdefault(op, []).append(trial)
                if op not in chosen or mounting_rank(setup, length) < mounting_rank(chosen[op], length):
                    chosen[op] = preferred = setup
        if pruned:
            debug_event("AUTO_TOOLING_PRUNED", operation=op, reason="CONFIRMED_DIE_AT_LOADING",
                        unique_setups=len(blocked_dies), skipped=pruned)
        if reused_screens:
            debug_event("AUTO_TOOLING_PRUNED", operation=op, reason="IDENTICAL_SCREENED_SETUP",
                        skipped=reused_screens)
        if op not in chosen and conditional_example is not None:
            example = conditional_example
        if example is not None and rejected is not None:
            rejected[op] = example
        if op not in chosen:
            if example is not None and previews is not None:
                previews[op] = example
            if error:
                incomplete[op] = error
            else:
                blocked.append(op)
    # No reduction in changeovers may weaken coverage or clamp support.
    # A simulation-only proposal cannot influence its neighbours.
    screened = choices.copy()
    for op, best in chosen.items():
        rank = mounting_rank(best, lengths[op])
        choices[op] = [t for t in choices[op] if not best.preview_clamp_minimum
                       and mounting_rank(t.setup, lengths[op]) == rank]
    winners = best_path(steps, choices, totals=metrics, weights=weights)
    if metrics:
        debug_event("AUTO_TOOLING_PLAN", selected=len(winners), operations=len(steps), **metrics)
    for op, trial in winners.items():
        chosen[op] = trial.setup
        if selected_orientations is not None:
            selected_orientations[op] = trial.reverse
        if alternatives is not None:
            options = {}
            for other in screened[op]:
                if other.setup.die.tool_id == trial.setup.die.tool_id and other.reverse == trial.reverse:
                    tool = other.setup.punch
                    options.setdefault((tool.tool_id, punch_angle(tool)), tool)
            alternatives[op] = list(options.values())
        debug_event("AUTO_TOOLING_HANDLING", operation=op, reverse_axis=trial.reverse,
                    gauge_rank=trial.gauge, candidates=len(choices[op]))
    for op, selected in tuple(chosen.items()):
        if getattr(selected, "preview_clamp_minimum", 0):
            if clamp_previews is not None:
                clamp_previews[op] = selected
            del chosen[op]
            blocked.append(op)
            debug_event("AUTO_TOOLING_CLAMP_PREVIEW", operation=op, punch=selected.punch.tool_id,
                        station_xm_mm=selected.station_xm_mm, minimum=selected.preview_clamp_minimum)
            continue
        debug_event("AUTO_TOOLING_SELECTED", operation=op, punch=selected.punch.tool_id,
                    die=selected.die.tool_id, punch_angle_deg=punch_angle(selected.punch),
                    punch_mm=(selected.effective_punch_length_mm() if selected.punch_section_spans_xm
                              else selected.active_bend_length_mm),
                    die_mm=(selected.effective_die_length_mm() if selected.die_section_spans_xm
                            else getattr(selected.die, "length_mm", None) if selected.tool_assembly
                            else selected.die_length_override_mm or selected.active_bend_length_mm),
                    station_xm_mm=selected.station_xm_mm, segments=selected.virtual_segments,
                    shortfall_per_side_mm=_shortfalls(selected, lengths[op]),
                    punch_spans_xm=selected.punch_section_spans_xm,
                    die_spans_xm=selected.die_section_spans_xm)
    if totals:
        elapsed = perf_counter() - run_start
        debug_event("AUTO_TOOLING_PROFILE", elapsed_seconds=elapsed, stage_seconds=totals,
                    outside_trials_seconds=max(0., elapsed - sum(totals.values())))
    _resources("finish")
    return chosen, blocked, incomplete


def operation_plan(steps, chosen, manual):
    # Missing keys mean manual mode. Explicit empty setups keep failed
    # operations distinct, including when the entire search failed.
    plan = dict(chosen)
    for step in steps:
        if step.operation_id not in chosen:
            plan[step.operation_id] = ToolingSetup2D(
                visible=False, match_active_bend_length=manual.match_active_bend_length)
            debug_event("AUTO_TOOLING_UNASSIGNED", operation=step.operation_id)
    return plan


def playback_plan(plan, previews):
    """Use rejected geometry only for animation of otherwise empty steps."""
    playback = dict(plan)
    for op, (setup, hits) in previews.items():
        if op in plan and plan[op].die is None and hits:
            playback[op] = replace(setup, visible=True)
            debug_event("AUTO_TOOLING_REJECTED_PREVIEW", operation=op,
                        punch=setup.punch.tool_id, die=setup.die.tool_id)
    return playback


def segment_summary(setup):
    stack = getattr(setup, "station_layout", None)
    if stack:
        layout = stack.layout
        parts = [f"{p.tool} × {p.length:g} @ {p.x:+g}" + (" ↻180°" if p.reverse else "")
                 + (f" {tr(p.side)} {p.cut:g}" if p.side else "") for p in layout.pieces]
        return f"{layout.name} · X={layout.origin:+g} · " + " / ".join(parts)
    assembly = getattr(setup, "tool_assembly", None)
    if getattr(assembly, "punch_cutouts_mm", None) is not None:
        def describe_spans(spans):
            return " + ".join(f"{end-start:g}" for start, end in spans)
        punch = describe_spans(assembly.punch_spans_xm)
        die = describe_spans(assembly.die_spans_xm)
        station = f" · X ({tr('bend')}) = {setup.station_xm_mm:+.2f} {tr('unit_mm')}" if setup.station_xm_mm else ""
        return (f"{tr('applied_layout')} · {tr('punch_segments')}: {punch} {tr('unit_mm')}"
                f" · X = {assembly.punch_center_xm:+.2f} {tr('unit_mm')}"
                + (f" / {tr('die_segments')}: {die} {tr('unit_mm')}" if die else "") + station)
    if not setup.virtual_segments:
        return ""
    def describe(parts):
        if not parts:
            return "— (" + tr("virtual") + ")"
        return " + ".join(f"{size:g}" + (f" ({tr(side)} {width:g})" if side else "")
                          for size, side, width in parts)
    punch, die = setup.virtual_segments
    lengths = f"{setup.active_bend_length_mm:g} mm"
    if getattr(setup, "die_length_override_mm", None):
        lengths = f"{tr('punch')} {lengths} / {tr('die')} {setup.die_length_override_mm:g} mm"
    return (f"{tr('virtual')} {lengths} · "
            f"{tr('punch_segments')}: {describe(punch)} / {tr('die_segments')}: {describe(die)}")


def independent_search_base(current):
    """Auto Tooling starts from a neutral stock search, not a mounted pair.

    Keep global collision policy, but discard all selected profiles, fixed
    spans, lengths and station positions. The real stock/clamp planner and
    the exact screen still determine every candidate's actual geometry.
    """
    return ToolingSetup2D(match_active_bend_length=True,
        allow_end_zone_collision=bool(getattr(current, "allow_end_zone_collision", False)),
        end_zone_length_mm=float(getattr(current, "end_zone_length_mm", 10.)),
        punch_clearance_mm=float(getattr(current, "punch_clearance_mm", 5.)))


def _has_pair(setup):
    return setup is not None and getattr(setup, "punch", None) is not None and getattr(setup, "die", None) is not None


def commit_independent_selection(panel, cycle, steps, chosen, previews, orientations, locked):
    """Publish only screened winners; preserve previous assignments on failure.

    Rejected candidates and conditional clamp proposals never become the
    effective tools for a later ordinary Mesh check. The caller has already
    checked cancellation, stock fingerprints and the complete input identity.
    """
    previous = dict(getattr(panel, "_station_tools", panel._operation_tools)())
    operations = {step.operation_id for step in steps}
    old_plan = getattr(panel, "_auto_plan", None)
    # The earlier auto plan may include operations outside this search. Keep
    # their actual assignments; never accidentally erase them on a prefix run.
    preserved = ({op: setup for op, setup in old_plan[1].items() if op not in operations}
                 if old_plan is not None and old_plan[0] == panel._tool_plan_key() else {})
    previous = {op:setup for op,setup in previous.items() if op in operations}
    for step in steps:
        if step.operation_id not in previous and _has_pair(panel.tooling_setup):
            previous[step.operation_id] = copy(panel.tooling_setup)
    retained = {step.operation_id for step in steps
                if step.operation_id not in chosen and _has_pair(previous.get(step.operation_id))}
    if not chosen:
        return retained

    manual = dict(panel._operation_overrides)
    for op in chosen:
        manual.pop(op, None)
    # Previous explicit unavailable rows stay unavailable; absent rows are
    # represented by an empty setup rather than an implicit new tool.
    plan = {**preserved, **operation_plan(steps, {**previous, **chosen}, independent_search_base(panel.tooling_setup))}
    playback = playback_plan(plan, {op:v for op,v in previews.items()
                                    if op not in retained and op not in manual})
    for op in manual:
        plan.pop(op, None)
        playback.pop(op, None)
    panel._operation_overrides = manual
    panel._automatic_loading = dict(getattr(panel, "_automatic_loading", {}))
    panel._automatic_loading.update({op: reverse for op, reverse in orientations.items()
                                     if op in chosen and op not in locked})
    panel._tooling_sections_preview = None
    panel._station_key = None
    panel._machine_gauge_envelope_cache = None
    panel._latest_native_collision = None
    panel._collision_inspection = None
    getattr(panel, "_manual_3d_verdicts", {}).clear()
    getattr(panel, "_manual_retract_verdicts", {}).clear()
    # A proposed assisted retract belonged to the old tool geometry.
    getattr(cycle, "assisted_retract_preview_bends", set()).difference_update(
        step.bend_id for step in steps if step.operation_id in chosen)
    cycle.loading_orientation_by_bend = panel._effective_operation_orientation_map()
    panel._auto_plan = (panel._tool_plan_key(), plan, playback)
    cycle.bind_operation_tools(getattr(panel, "_station_tools", panel._operation_tools)())
    return retained


def run(panel, QtCore, QtWidgets):
    if panel.session is None or panel._task_progress_busy or panel.timer.isActive():
        return
    box = QtWidgets.QMessageBox
    title = tr("auto_tooling")
    # Current manual bindings can be unavailable or stale. That is precisely
    # when a fresh library search is useful; do not validate them as search
    # prerequisites. The source part and all candidate stock are still checked.
    from .collision_identity import verify_source
    from .operation_scope import prepare_operations
    try:
        verify_source(panel)
        steps = prepare_operations(panel)
    except (ValueError, OSError) as exc:
        box.warning(panel, title, tr_message(exc))
        return
    debug_event("AUTO_TOOLING_SCOPE", operations=[s.operation_id for s in steps],
                total=len(panel.session.controller.operation_steps))
    from .screen_job import start_screen_job
    start_screen_job(panel, QtCore, QtWidgets, title, len(steps),
                     lambda job: _run_selection(panel, QtCore, QtWidgets, title, steps, job))


def _run_selection(panel, QtCore, QtWidgets, title, steps, job):
    from ..ui.mesh_preferences import mesh_defaults, shortfall_limits, shortfall_warning
    budget, overlap = mesh_defaults()
    deadline=perf_counter()+budget
    box = QtWidgets.QMessageBox
    def progress(index, op, punch, die):
        panel.status.setText(f"{title} {index+1}/{len(steps)} · {op} · {punch_label(punch)} / {die.name}")
        job.progress(index, panel.status.text())

    cycle = panel._ensure_press_cycle_controller()
    key = panel._tool_plan_key()
    weights = panel._selected_operation_weights() if isinstance(getattr(panel, "_operation_weights", None), dict) else None
    previews, alternatives, reasons = {}, {}, {}
    selected_orientations, metrics = {}, {}
    model = getattr(panel, "backgauge_model", None)
    automatic_gauge = getattr(model, "cad_geometry_enabled", False) is True and model.automatic
    gauge = None
    if automatic_gauge:
        from .backgauge_preview import SelectionGauge
        gauge = SelectionGauge(panel)
    locked = {s.operation_id for s in steps
              if (s.operation_id in panel._manual_operation_orientation_overrides
                  or s.bend_id in panel._manual_orientation_overrides
                  or s.operation_id in panel._fast_advisory_orientation_keys
                  or s.operation_id in (getattr(model, "surfaces", None) or {})
                  or (model is not None and not model.automatic
                      and (s.operation_id in model.positions or s.bend_id in model.positions)))}
    from ..core.kinematics2d.virtual_segments import inventory
    tools = tuple(panel.tool_library.list_tools())
    from .collision_identity import catalogue_revision
    # Candidate stock outside the current applied plan is also part of a search.
    candidates_revision = catalogue_revision(panel.tool_library, tools)
    stock_lines = []
    for tool in tools:
        yield None
        state, path, rows = inventory(tool)
        debug_event("AUTO_TOOLING_INVENTORY", tool=tool.tool_id, state=state,
                    sidecar=path, rows=rows)
        sizes = " + ".join(f"{r['quantity']} × {r['length_mm']:g}" for r in rows)
        total = sum(r["quantity"] * r["length_mm"] for r in rows)
        info = f"{sizes} = {total:g} mm" if sizes else {
            "EMPTY": "0 mm", "INVALID": tr("invalid_configuration"),
            "NO_SIDECAR": "— .tooling.json", "NO_CAD": "— FCStd",
        }.get(state, "—")
        stock_lines.append(f"{tool.name} · {info}")
    search_base = independent_search_base(panel.tooling_setup)
    search_cycle = copy(cycle)
    search_cycle.tooling = search_cycle.manual_tooling = search_base
    search_cycle.assisted_retract_preview_bends = set()
    from .operation_state import locks
    protected = locks(panel)
    applied = panel._station_tools() if protected else {}
    pinned = {s.operation_id: applied.get(s.operation_id, panel.tooling_setup)
              for s in steps if s.operation_id in protected}
    locked.update(pinned)
    chosen, blocked, incomplete = yield from _selection_steps(
        panel.session, search_cycle, steps, tools, budget, overlap, progress,
        panel._virtual_clamps(),
        rejected=previews, alternatives=alternatives, reasons=reasons,
        # Independent Auto never mounts a one-clamp proposal. Reject the
        # physically unsupported stock before running hypothetical Mesh.
        background=True, pinned=pinned,
        limits=shortfall_limits(), selected_orientations=selected_orientations,
        locked_orientations=locked, gauge=gauge, metrics=metrics, weights=weights,
        search_base=search_base, deadline=deadline)
    yield None  # Deliver any cancellation queued during the last CAD call.
    if candidates_revision != catalogue_revision(panel.tool_library, tools):
        raise ValueError(tr("part_sequence_or_tooling_has_changed"))
    job.before_commit()
    if (key != panel._tool_plan_key() or model is not getattr(panel, "backgauge_model", None)
            or (weights is not None and weights != panel._selected_operation_weights())):
        raise ValueError(tr("part_sequence_or_tooling_has_changed"))
    # A rejected orientation is useful in the trial log, but it does not
    # describe the mounted tool after a successful 180-degree retry.
    previews = {op: example for op, example in previews.items() if op not in chosen}
    retained = commit_independent_selection(panel, cycle, steps, chosen, previews,
                                            selected_orientations, locked)
    panel._backgauge_preview_cache.clear()
    panel._latest_mesh_collision = None
    panel._set_collision_views(
        tuple(hit for _, hits in previews.values() for hit in hits),
        {op: setup for op, (setup, _) in previews.items()},
    )
    panel._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
    from ..ui.operation_checks import verdict, unrepresented_zone_warning
    geometry_warning = unrepresented_zone_warning(panel.session)
    lines = []
    checks = {}
    for index, step in enumerate(steps):
        op = step.operation_id
        selected = chosen.get(op)
        hits = previews[op][1] if op in previews else ()
        notes = [] if selected else list(reasons.get(op, ()))
        if geometry_warning:
            notes.append(geometry_warning)
        if selected and selected.virtual_segments and not all(selected.virtual_segments) and stock_lines:
            missing = [tr(kind) for kind, parts in zip(("punch", "die"), selected.virtual_segments)
                       if not parts]
            if any(getattr(tool, "source_file", None) for tool in (selected.punch, selected.die)):
                notes.append(tr("segments") + " · " + " / ".join(missing) + " · " + tr("virtual"))
        if op in incomplete:
            notes.insert(0, incomplete[op])
        if not selected:
            notes.insert(0, tr("auto_tooling_failed"))
            if op in retained:
                notes.insert(0, tr("auto_tooling_fallback"))
        # Gauge and shortening evidence must describe the accepted setup,
        # not a retained manual selection or a rejected trial.
        shown = selected
        if shown and shown.punch and (shown.match_active_bend_length or getattr(shown, "station_layout", None)):
            size = dist(*panel.session.fold_state.bends[step.bend_id].axis_xyz)
            if any(value > 1e-6 for value in _shortfalls(shown, size)):
                notes.append(shortfall_warning())
        if any(hit.get("conditional") for hit in hits):
            notes.append(tr("horn_hint"))
        if shown and getattr(getattr(panel, "backgauge_model", None), "cad_geometry_enabled", False) is True:
            stop = panel._backgauge_preview_position(index, shown)
            if stop and stop[1]:
                notes.append(tr("backgauge") + " · " + stop[1])
            elif not stop or not stop[0]:
                notes.append(tr("backgauge") + " · " + tr("stop_unavailable"))
        # Hits belong to the separate rejected-candidate viewer; never
        # attribute them to the operator's previous actual tool.
        checks[op] = verdict(hits if op not in retained else (),
                             complete=bool(selected) and not geometry_warning, notes=notes)
        if notes or hits:
            lines.append(op + " · " + checks[op][1].replace("\n", " · "))
    panel._operation_checks = checks
    panel._publish_mesh_evidence()
    panel._update_operations_visual_state()
    panel._update_3d_preview(force=True)
    short_lines = []
    for step in steps:
        setup = chosen.get(step.operation_id)
        if setup and setup.punch and (setup.match_active_bend_length or getattr(setup, "station_layout", None)):
            size = dist(*panel.session.fold_state.bends[step.bend_id].axis_xyz)
            upper, lower = _shortfalls(setup, size)
            if upper or lower:
                short_lines.append(f"{step.operation_id} · {tr('punch')} −{upper:g} mm / {tr('die')} −{lower:g} mm")
    from .operation_scope import scope_notice
    scope = scope_notice(panel.session, steps)
    success = not lines
    if success:
        lines.append(tr("no_collisions_found_at_the_checked_positions" if scope else "auto_tooling_ok"))
    if scope:
        lines.append(scope)
    lines.insert(1, tr("sequence") + ": " + " → ".join(step.operation_id for step in steps))

    if len(steps) > 1 and len(chosen) == len(steps) and metrics:
        lines.append(f"{tr('punch')} / {tr('die')} · {tr('change').strip()} ×{metrics['tool_changes']}"
                     f"   ·   {tr('segments')} ↔ ×{metrics['segment_moves']}"
                     f"   ·   {tr('part_rotation')} ×{metrics['turns'] + metrics['flips']}")
        lines.append(f"{tr('tooling_penalty')} · {metrics['penalty']:.2f}")
    if short_lines:
        lines[:0] = [shortfall_warning(), *short_lines]
    if any(s.virtual_segments for s in chosen.values()):
        lines.append(tr("suggested_segment_layout_visual_only"))
    panel.status.setText(lines[0])
    summary = tr("no_collisions_found_at_the_checked_positions" if scope else "auto_tooling_ok") if success else (
        tr("auto_tooling_failed") if len(chosen) != len(steps) else lines[0])
    if scope:
        summary += " · " + scope
        panel.status.setText(summary)
    panel._set_task_result("Mesh", "done" if success and not short_lines and not scope else "warning",
                           summary, "\n".join(lines))
    panel._mesh_task_result_identity = panel._mesh_collision_identity
    if chosen:
        from ..bcode.checkpoint import checkpoint
        checkpoint(panel)
    if stock_lines and any(s.virtual_segments and not all(s.virtual_segments)
                           for s in (*chosen.values(), *(v[0] for v in previews.values()))):
        lines.extend([tr("segments"), *stock_lines])
        stock_lines = []
    summary_count = len(lines)
    for op, setup in chosen.items():
        degrees = 180 if selected_orientations.get(op) else 0
        lines.append(f"{op} · {punch_label(setup.punch)} / {setup.die.name} · {tr('part_rotation')} {degrees}°")
        summary = segment_summary(setup)
        if summary:
            lines.append(summary)
        options = alternatives[op]
        if len(options) > 1:
            lines.append("    " + tr("punches", count=len(options)) + " · " +
                         ", ".join(punch_label(p) for p in options))
    view = None
    dialog = box(panel)
    dialog.setWindowTitle(title)
    dialog.setIcon(box.Information if success and not short_lines and not scope else box.Warning)
    dialog.setStandardButtons(box.Ok)
    if previews:
        lines.append("\n" + tr("mesh_collisions") + " · " + tr("rejected"))
        view = dialog.addButton(tr("show_collision_in_3d"), box.ActionRole)
        for op, (s, _) in previews.items():
            lines.append(f"{op} · {punch_label(s.punch)} / {s.die.name}")
            summary = segment_summary(s)
            if summary:
                lines.append(summary)
    if stock_lines:
        lines.extend(["", tr("segments"), *stock_lines])
    dialog.setTextFormat(QtCore.Qt.PlainText)
    dialog.setText(lines[0])
    summary_count = min(summary_count, 8)
    if len(lines) > 8 or any(len(line) > 110 for line in lines[summary_count:]):
        dialog.setDetailedText("\n".join(lines[summary_count:]))
        lines = lines[:summary_count]
        if previews:
            lines.append(tr("mesh_collisions") + " · " + tr("rejected"))
    dialog.setInformativeText("\n".join(lines[1:]))
    (getattr(dialog, "exec", None) or dialog.exec_)()
    if view is not None and dialog.clickedButton() is view:
        panel._show_next_mesh_collision()
