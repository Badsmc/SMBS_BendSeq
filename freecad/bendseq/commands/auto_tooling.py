"""On-demand library selection for the fixed manual operation timeline."""
from dataclasses import replace
from collections import deque
from math import dist
from time import perf_counter

from ..core.kinematics2d.punch_orientation import oriented_punch, punch_angle, punch_label
from ..core.kinematics2d.flange_die_check import assess_flanges
from ..core.kinematics2d.mesh_sequence_screen import PanelGeometry, ScreenProfile, SheetSamples, screen_mesh_sequence, mesh_steps, run_inline
from ..core.kinematics2d.tooling_25d import ToolKind, ValidationStatus, ToolingSetup2D
from ..core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
from ..core.kinematics2d.developer_debug_log import debug_event, is_debug_log_enabled
from ..ui.localization import tr, tr_message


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
    for die in dies:
        rows = inventory_by_id.get(die.tool_id)
        if not rows:
            continue
        quantities = {}
        for row in rows:
            size = row["length_mm"]
            quantities[size] = quantities.get(size, 0) + row["quantity"]
        stock = [dict(length_mm=size, quantity=count) for size, count in quantities.items()]
        combinations, _ = _segment_combinations(
            stock, length, max(row["length_mm"] for row in rows), shortfall_mm=2*limit)
        combinations = [pair for pair in combinations if 0 < pair[0] and sum(q for _, q in pair[1]) <= 512]
        if not combinations:
            continue
        total, counts = min(combinations, key=lambda pair: (
            pair[0] < length-1e-6, abs(pair[0]-length), sum(q for _, q in pair[1])))
        result[die.tool_id] = tuple((size, "", 0) for size, qty in counts for _ in range(qty))

    def rank(die):
        parts = result.get(die.tool_id, ())
        total = sum(size for size, _, _ in parts)
        return not parts, total < length-1e-6, abs(total-length), len(parts)
    return sorted(dies, key=rank), result


def _resources(stage):
    if not is_debug_log_enabled():
        return
    from ..core.kinematics2d.native_tool_loader import native_cache_stats
    from .process_memory import memory_sample
    debug_event("AUTO_TOOLING_RESOURCES", stage=stage, cache=native_cache_stats(),
                **memory_sample())


def candidate_setup(base, punch, die, length, clamps=None, *, failure=None, planner=None, die_parts=None):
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
        spans = verified_fixed_tool_spans(setup)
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
                spans = verified_fixed_tool_spans(setup)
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
    key = p_path, length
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


def _stock_covers_bend(setup, length):
    native = verified_fixed_tool_spans(setup)
    x = setup.station_xm_mm
    return all(lo <= x - length / 2 + 1e-6 and hi >= x + length / 2 - 1e-6
               for lo, hi in (native.punch_span_xm, native.die_span_xm))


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
            continue
        for size in sorted({size for size, _ in combos}, reverse=True):
            if not 0 < size < length - 1e-6 or (length-size)/2 > limit:
                continue
            from ..core.kinematics2d.virtual_segments import stationed_punch
            parts = stationed_punch(tool, size, clamps)[1] if index == 0 else layout(tool, size, punch=False)
            if size != original[index] and parts and abs(sum(part[0] for part in parts)-size) <= 1e-6:
                sizes.append((size, parts))
        log_sizes("AVAILABLE" if len(sizes) > 1 else "NO_SUPPORTED_STOCK_IN_RANGE")
    # Keep every fallback. A bounding box is only a hint, never a clearance test.
    for kind, sizes in zip(("punch", "die"), options):
        target = (targets or {}).get(kind)
        if target:
            sizes.sort(key=lambda item: (item[0] >= target, -item[0]))
    for punch, upper in options[0]:
        for die, lower in options[1]:
            if (punch, die) == original:
                continue
            from ..core.kinematics2d.virtual_segments import punch_station
            yield replace(setup, active_bend_length_mm=punch, station_xm_mm=punch_station(punch, clamps),
                          length_override_mm=punch if punch != length else None,
                          die_length_override_mm=die, virtual_segments=(upper, lower))


def _shortfalls(setup, length):
    punch = setup.length_override_mm or length
    die = setup.die_length_override_mm or punch
    return tuple(max(0., (length-size)/2) for size in (punch, die))


def select_tools(*args, **kwargs):
    return run_inline(_selection_steps(*args, **kwargs))


def _minimize_changes(steps, choices):
    """Dynamic programming over screened candidates. Gaps split the plan."""
    plan = {}
    frontier, keys = [], []
    def finish():
        if frontier:
            node = min(frontier, key=lambda entry: entry[0])
            while node:
                _, op, setup, node = node
                plan[op] = setup

    for step in steps:
        op = step.operation_id
        if not choices.get(op):
            finish()
            frontier, keys = [], []
            continue
        # Decode each setup only once per row. Keep the same lexicographic
        # priorities and first-on-tie behaviour for all screened candidates.
        row = []
        next_keys = []
        for setup in choices[op]:
            die_id, punch_id = setup.die.tool_id, setup.punch.tool_id
            angle = punch_angle(setup.punch)
            span = (setup.active_bend_length_mm, setup.die_length_override_mm,
                    setup.virtual_segments, setup.tool_assembly, setup.station_xm_mm)
            best = prev = None
            for node, (die, punch, mount, stock) in zip(frontier, keys):
                total, dies, flips, lengths = node[0]
                swap_die, swap_punch = die != die_id, punch != punch_id
                moves = total + swap_die + swap_punch
                if best is not None and moves > best[0]:
                    continue
                cost = (moves, dies + swap_die, flips + (not swap_punch and mount != angle),
                        lengths + (stock != span))
                if best is None or cost < best:
                    best, prev = cost, node
            row.append((best or (0, 0, 0, 0), op, setup, prev))
            next_keys.append((die_id, punch_id, angle, span))
        keys = next_keys
        frontier = row
    finish()
    return plan


def _selection_steps(session, cycle, steps, tools, budget, overlap, progress, clamps=None, *, previews=None, alternatives=None, rejected=None, stock_failures=None, reasons=None, pinned=None, clamp_previews=None, background=False, limits=(0., 0.)):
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
    choices = {}
    base = getattr(cycle, "manual_tooling", cycle.tooling)
    panel_geometry = PanelGeometry()
    planner = None
    if clamps is not None and not base.match_active_bend_length:
        from ..core.kinematics2d.segment_assembly_planner import selection_planner
        planner = selection_planner(clamps)
    preferred = base
    layout_cache = {}
    if is_debug_log_enabled():
        debug_event("AUTO_TOOLING_LIBRARY", punches=[p.tool_id for p in punches],
                    dies=[d.tool_id for d in dies])
    steps = tuple(steps)
    from ..core.kinematics2d.virtual_segments import inventory
    die_stock = {}
    die_cache = {}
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
        sheet_samples = SheetSamples()
        length = dist(*session.fold_state.bends[step.bend_id].axis_xyz)
        if base.match_active_bend_length:
            from ..core.kinematics2d.native_tool_loader import prioritize_native_lengths
            upcoming = []
            for future in steps[index:index + 12]:
                assigned = (pinned or {}).get(future.operation_id, base)
                if assigned.match_active_bend_length:
                    upcoming.append(getattr(assigned, "length_override_mm", None) or
                                    dist(*session.fold_state.bends[future.bend_id].axis_xyz))
            prioritize_native_lengths(upcoming)
        # Keep the die if possible, then prefer the last successful punch.
        dies.sort(key=lambda d: d.tool_id != getattr(preferred.die, "tool_id", None))
        punches.sort(key=lambda p: p.tool_id != getattr(preferred.punch, "tool_id", None))
        error = None
        chosen_options = []
        conditional_example = None
        example = None
        def record(punch, die, result, detail=""):
            if reasons is not None and isinstance(detail, dict):
                from ..ui.operation_checks import failure_text
                message = failure_text(result, length, detail)
                if message:
                    reasons.setdefault(op, {})[message] = None
            if reasons is not None and result == "NATIVE_STOCK_COVERAGE":
                reasons.setdefault(op, {})[tr("stock_for_length_missing", length=length)] = None
            elapsed = perf_counter() - started
            extra = {}
            if profile is not None:
                stages = dict(profile.seconds, setup=setup_seconds)
                stages["other"] = max(0., elapsed - sum(stages.values()))
                for name, seconds in stages.items():
                    totals[name] = totals.get(name, 0.) + seconds
                extra["stage_seconds"] = stages
            debug_event("AUTO_TOOLING_TRIAL", operation=op, punch=punch.tool_id,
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
        ordered_dies, lower_by_id = dies, {}
        if die_stock and not fixed:
            cache_key = (length, tuple(d.tool_id for d in dies))
            if cache_key not in die_cache:
                die_cache[cache_key] = _die_layouts(dies, die_stock, length, limits[1])
            ordered_dies, lower_by_id = die_cache[cache_key]
        for die in ((fixed.die,) if fixed else ordered_dies):
            if die_stock and not fixed and die.tool_id not in lower_by_id:
                if reasons is not None:
                    msg = f"{die.tool_id} · " + tr("stock_for_length_missing", length=length)
                    reasons.setdefault(op, {})[msg] = None
                debug_event("AUTO_TOOLING_DIE_STOCK_MISSING", operation=op, die=die.tool_id, length_mm=length)
                continue
            if die.tool_id not in short or step.bend_id in short[die.tool_id]:
                debug_event("AUTO_TOOLING_SHORT_FLANGE", operation=op, die=die.tool_id)
                if not fixed:
                    if reasons is not None and die.tool_id in short:
                        data = assessments[die.tool_id]
                        msg = tr("flange_below_die_opening", bend=step.bend_id,
                                 flange=short[die.tool_id][step.bend_id], opening=data["opening_mm"],
                                 minimum=data["nominal_min_flange_mm"])
                        reasons.setdefault(op, {})[msg] = None
                    continue
            die_options = []
            # Try the previous mounting first. Retry only a blocked automatic
            # pair, keeping its length, sections and die exactly the same.
            queue = deque([(fixed.punch, fixed, False)]) if fixed else deque(
                (tool, None, hasattr(tool, "punch_reversed")) for tool in candidates)
            supported_stock = deque()
            shorter = deque()
            deferred = deque()
            while queue or supported_stock or shorter:
                if not queue:
                    if op in chosen:
                        break
                    retry_queue = supported_stock or shorter
                    tool, variants, retry = retry_queue[0]
                    try:
                        queue.append((tool, next(variants), retry))
                    except StopIteration:
                        retry_queue.popleft()
                        continue
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        error = str(exc)
                        retry_queue.popleft()
                        continue
                punch, prepared, can_reverse = queue.popleft()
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
                                                         failure=failure, planner=planner, die_parts=lower_by_id.get(die.tool_id))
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
                    # A different die can replace a clear pair only with
                    # strictly better segment coverage. Keep all alternatives
                    # for the winning die and never skip an unresolved bend.
                    if (op in chosen and setup.die.tool_id != chosen[op].die.tool_id
                            and sum(map(bool, setup.virtual_segments)) <=
                            sum(map(bool, chosen[op].virtual_segments))):
                        # This die could still win with a later punch. If it does,
                        # screen its deferred alternatives before reporting them.
                        if alternatives is not None:
                            deferred.append((punch, setup, can_reverse))
                            record(punch, die, "DEFERRED_LOWER_RANK")
                        else:
                            record(punch, die, "SKIPPED_LOWER_RANK")
                        continue
                    if (getattr(setup.tool_assembly, "punch_cutouts_mm", None) is not None
                            and not _stock_covers_bend(setup, length)):
                        record(punch, die, "NATIVE_STOCK_COVERAGE", length)
                        continue
                    debug_event("AUTO_TOOLING_SEGMENTS", operation=op, length_mm=length,
                                punch=punch.tool_id, die=die.tool_id, segments=setup.virtual_segments,
                                station_xm_mm=setup.station_xm_mm,
                                punch_spans_xm=setup.punch_section_spans_xm,
                                die_spans_xm=setup.die_section_spans_xm)
                    screen = mesh_steps if background else screen_mesh_sequence
                    previous_hits = sheet_samples.hits
                    previous_skips = sheet_samples.skips.copy()
                    previous_occ = sheet_samples.occ_calls, sheet_samples.occ_hits.copy(), sheet_samples.occ_seconds
                    report = screen(
                        session, cycle, (op,), start_index=index, operation_tools={op: setup},
                        budget_seconds=budget, min_overlap_mm3=overlap, panel_geometry=panel_geometry,
                        sheet_samples=sheet_samples, profile=profile,
                        stop_on_collision=fixed is None)
                    if background:
                        report = yield from report
                except Exception as exc:
                    error = tr_message(exc) or type(exc).__name__
                    record(punch, die, "ERROR", error)
                    continue
                rejected_early = (fixed is None and report.get("reason") == "FIRST_CONFIRMED_COLLISION"
                                  and bool(report["findings"]) and not report["unresolved"])
                if is_debug_log_enabled():
                    debug_event("AUTO_TOOLING_SCREEN", operation=op, punch=punch.tool_id,
                                die=die.tool_id, punch_angle_deg=punch_angle(punch), samples=report["samples"],
                                rejected_early=rejected_early,
                                model_span_mm=report.get("model_span_mm", {}),
                                shortfall_per_side_mm=_shortfalls(setup, length),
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
                if previews is not None or rejected is not None:
                    # Keep one coherent tool pose per operation, preferring
                    # confirmed interference to conditional end-zone overlap.
                    hits = tuple(report["findings"]) + tuple(
                        dict(hit, conditional=True) for hit in report["conditional_findings"])
                    if hits and (example is None or
                                 (example[1][0].get("conditional") and report["findings"])):
                        example = (setup, hits)
                if ((report["pending"] and not rejected_early) or report["unresolved"]
                        or not report["samples"]):
                    unresolved = next((h["reason"] for h in report["unresolved"]
                                       if isinstance(h, dict) and h.get("reason")), "")
                    error = (tr("auto_tooling_timeout") if report["reason"] == "TIME_BUDGET"
                             else tr_message(unresolved or report["reason"]) or tr("the_check_is_incomplete"))
                    record(punch, die, "INCOMPLETE", error)
                    continue
                if report["findings"] or report["conditional_findings"]:
                    if (not report["findings"] and rejected is not None
                            and conditional_example is None):
                        conditional_example = (setup, hits)
                    if (not fixed and prepared is None and setup.match_active_bend_length
                            and any(limits) and op not in chosen):
                        targets = _end_targets(report["findings"], length, setup.station_xm_mm)
                        debug_event("AUTO_TOOLING_LENGTH_RETRY", operation=op, punch=punch.tool_id,
                                    die=die.tool_id, target_span_mm=targets)
                        shorter.append((punch, _shorter_setups(setup, length, limits, clamps, targets), can_reverse))
                    if (not fixed and prepared is None and clamps is not None
                            and not preview_minimum and op not in chosen and setup.match_active_bend_length):
                        supported_stock.append((punch, _supported_stock_setups(
                            base, punch, die, length, clamps, layout_cache), can_reverse))
                    if can_reverse:
                        flipped = oriented_punch(punch, not punch.punch_reversed)
                        queue.appendleft((flipped, replace(setup, punch=flipped), False))
                    record(punch, die, "COLLISION" if report["findings"] else "CONDITIONAL")
                    continue
                record(punch, die, "CLEAR")
                die_options.append(punch)
                choices.setdefault(op, []).append(setup)
                # Rank only clear pairs. Keep the preferred die on ties.
                if (op not in chosen or
                        sum(map(bool, setup.virtual_segments)) >
                        sum(map(bool, chosen[op].virtual_segments))):
                    chosen[op] = preferred = setup
                    chosen_options = die_options
                    if deferred:
                        queue.extend(deferred)
                        deferred.clear()
            if op in chosen and (not preferred.virtual_segments or all(preferred.virtual_segments)):
                break
        if alternatives is not None and chosen_options:
            alternatives[op] = chosen_options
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
    # Preserve stock coverage and avoid introducing a shortfall for fewer changes.
    for op, best in chosen.items():
        def rank(candidate):
            size = candidate.active_bend_length_mm or 0
            return (sum(map(bool, candidate.virtual_segments)), candidate.length_override_mm,
                    candidate.die_length_override_mm, size)
        choices[op] = [candidate for candidate in choices[op] if rank(candidate) == rank(best)]
    chosen.update(_minimize_changes(steps, choices))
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
                    station_xm_mm=selected.station_xm_mm,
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


def run(panel, QtCore, QtWidgets):
    if panel._task_progress_busy or panel.timer.isActive():
        return
    box = QtWidgets.QMessageBox
    title = tr("auto_tooling")
    steps = panel.session.controller.operation_steps
    prefix = tuple(panel._manual_sequence_prefix)
    if not steps or (not panel.session.controller.has_stages and prefix != tuple(panel.session.bend_order)):
        box.warning(panel, title, tr("auto_tooling_order"))
        return
    from .screen_job import start_screen_job
    start_screen_job(panel, QtCore, QtWidgets, title, len(steps),
                     lambda job: _run_selection(panel, QtCore, QtWidgets, title, steps, job))


def _run_selection(panel, QtCore, QtWidgets, title, steps, job):
    from ..ui.mesh_preferences import mesh_defaults, shortfall_limits, shortfall_warning
    box = QtWidgets.QMessageBox

    def progress(index, op, punch, die):
        panel.status.setText(f"{title} {index+1}/{len(steps)} · {op} · {punch_label(punch)} / {die.name}")
        job.progress(index, panel.status.text())

    cycle = panel._ensure_press_cycle_controller()
    key = panel._tool_plan_key()
    previews, alternatives, reasons, proposals = {}, {}, {}, {}
    from ..core.kinematics2d.virtual_segments import inventory
    tools = tuple(panel.tool_library.list_tools())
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
    chosen, blocked, incomplete = yield from _selection_steps(
        panel.session, cycle, steps, tools, *mesh_defaults(), progress,
        panel._virtual_clamps() if cycle.manual_tooling.match_active_bend_length else panel._current_clamp_config(),
        rejected=previews, alternatives=alternatives, reasons=reasons,
        pinned=dict(panel._operation_overrides), clamp_previews=proposals, background=True, limits=shortfall_limits())
    yield None  # Deliver any cancellation queued during the last CAD call.
    job.before_commit()
    if key != panel._tool_plan_key():
        raise ValueError(tr("part_sequence_or_tooling_has_changed"))
    # A rejected orientation is useful in the trial log, but it does not
    # describe the mounted tool after a successful 180-degree retry.
    previews = {op: example for op, example in previews.items() if op not in chosen and op not in proposals}
    plan = operation_plan(steps, {**chosen, **proposals, **panel._operation_overrides}, cycle.manual_tooling)
    playback = playback_plan(plan, previews)
    for op in panel._operation_overrides:
        plan.pop(op, None)
        playback.pop(op, None)
    panel._auto_plan = (key, plan, playback)
    cycle.bind_operation_tools(getattr(panel, "_station_tools", panel._operation_tools)(playback=True))
    panel._backgauge_preview_cache.clear()
    panel._latest_mesh_collision = None
    panel._set_collision_views(
        tuple(hit for _, hits in previews.values() for hit in hits),
        {op: setup for op, (setup, _) in previews.items()},
    )
    panel._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
    from ..ui.operation_checks import verdict
    lines = []
    checks = {}
    for index, step in enumerate(steps):
        op = step.operation_id
        selected = chosen.get(op) or proposals.get(op)
        hits = previews[op][1] if op in previews else ()
        notes = [] if selected else list(reasons.get(op, ()))
        if op in proposals:
            notes.append(tr("single_clamp_preview", count=selected.preview_clamp_minimum))
        if op in incomplete:
            notes.insert(0, incomplete[op])
        if not selected and not notes and not hits:
            notes.append(tr("select_a_punch_and_die_first"))
        if selected and op in panel._operation_overrides:
            warning = panel._flange_die_warning(step.bend_id, selected)
            if warning:
                notes.append(warning)
        # A gauge warning describes only the displayed setup, never all rejected candidates.
        shown = selected or (previews[op][0] if op in previews else None)
        if shown and getattr(getattr(panel, "backgauge_model", None), "cad_geometry_enabled", False) is True:
            stop = panel._backgauge_preview_position(index, shown)
            if stop and stop[1]:
                notes.append(tr("backgauge") + " · " + stop[1])
        checks[op] = verdict(hits, complete=bool(selected), notes=notes)
        if notes or hits:
            lines.append(op + " · " + checks[op][1].replace("\n", " · "))
    panel._operation_checks = checks
    panel._update_operations_visual_state()
    panel._update_3d_preview(force=True)
    short_lines = []
    for step in steps:
        setup = panel._operation_overrides.get(step.operation_id) or chosen.get(step.operation_id)
        if setup and setup.punch and setup.match_active_bend_length:
            size = dist(*panel.session.fold_state.bends[step.bend_id].axis_xyz)
            upper, lower = _shortfalls(setup, size)
            if upper or lower:
                short_lines.append(f"{step.operation_id} · {tr('punch')} −{upper:g} mm / {tr('die')} −{lower:g} mm")
    success = not lines
    if success:
        lines.append(tr("auto_tooling_ok"))

    if short_lines:
        lines[:0] = [shortfall_warning(), *short_lines]
    if any(s.virtual_segments for s in chosen.values()):
        lines.append(tr("suggested_segment_layout_visual_only"))
    panel.status.setText(lines[0])
    if stock_lines and any(s.virtual_segments and not all(s.virtual_segments)
                           for s in (*chosen.values(), *(v[0] for v in previews.values()))):
        lines.extend([tr("segments"), *stock_lines])
        stock_lines = []
    summary_count = len(lines)
    for op, setup in chosen.items():
        lines.append(f"{op} · {punch_label(setup.punch)} / {setup.die.name}")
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
    dialog.setIcon(box.Information if success and not short_lines else box.Warning)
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
