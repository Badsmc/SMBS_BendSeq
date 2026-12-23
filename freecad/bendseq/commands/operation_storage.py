"""Per-operation assignments for the native FCStd session attachment."""
from dataclasses import dataclass, replace
from math import dist
from functools import lru_cache

from ..core.kinematics2d.punch_orientation import oriented_punch
from ..core.kinematics2d.tooling_25d import ToolKind, ToolingError, ToolingSetup2D, ValidationStatus
from ..integration.fcstd_session_store import matches_tool_reference
from ..bcode.tool_references import reference as tool_reference


@dataclass
class UnavailablePair(ToolingSetup2D):
    """Keep the original references for a later reload, never draw a substitute."""
    saved_row: dict | None = None
    visible: bool = False


def punch_layout(setup):
    """Distinguish a solid section from a handed assembly of the same length."""
    if not setup.match_active_bend_length or not setup.virtual_segments or not setup.virtual_segments[0]:
        return None
    return dict(station_xm_mm=setup.station_xm_mm,
                segments=[list(part) for part in setup.virtual_segments[0]])


def verify_punch_layout(setup, saved):
    # Rebuild from current inventory and clamp geometry. Never install raw
    # spans from the document or silently exchange horns for a plain tool.
    if saved is not None and punch_layout(setup) != saved:
        from ..ui.localization import tr
        raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))


def assignment_row(setup, pinned, *, reference=None):
    if isinstance(setup, UnavailablePair) and setup.saved_row is not None:
        return dict(setup.saved_row)
    if reference is None:
        reference = lambda profile: tool_reference(profile) if profile is not None else None
    row = assignment_settings(setup, pinned)
    row.update(punch=reference(setup.punch), die=reference(setup.die))
    if getattr(setup, "station_layout", None):
        row["station"] = setup.station_layout.layout.to_dict()
        refs = {}
        for profile in setup.station_layout.profiles:
            kind = profile.kind.value.lower()
            ref = reference(profile)
            table = refs.setdefault(kind, {})
            if profile.tool_id in table and table[profile.tool_id] != ref:
                raise ValueError("Conflicting station tool revisions: " + profile.tool_id)
            table[profile.tool_id] = ref
        if refs:
            row["station_refs"] = refs
    return row


def assignment_settings(setup, pinned):
    """Shared assignment fields; references are captured separately."""
    row = dict(pinned=pinned,
                punch_reversed=bool(getattr(setup.punch, "punch_reversed", False)),
                virtual=bool(setup.match_active_bend_length),
                length_mm=setup.length_override_mm, die_length_mm=setup.die_length_override_mm)
    if getattr(setup, "station_layout", None):
        return row
    upper = punch_layout(setup)
    if upper and setup.punch is not None and setup.die is not None:
        row["punch_layout"] = upper
    assembly = getattr(setup, "tool_assembly", None)
    if getattr(assembly, "punch_cutouts_mm", None) is not None:
        row["supported_stock"] = {
            "station_xm_mm": setup.station_xm_mm,
            "punch_spans_xm": tuple(tuple(span) for span in assembly.punch_spans_xm),
            "die_spans_xm": tuple(tuple(span) for span in assembly.die_spans_xm),
        }
    return row


def capture(panel):
    tools = panel._operation_tools()  # Never persist rejected preview geometry.
    prior_session, prior_refs, token = getattr(panel, "_bcode_profile_bindings", (None, {}, None))
    if prior_session is panel.session and hasattr(panel, "_station_tools"):
        # If B-Code is temporarily incomplete, retain all originally bound
        # operations, including effective defaults, in the recovery envelope.
        tools = dict(panel._station_tools())
        base = panel.tooling_setup
        if base.punch is not None and base.die is not None:
            for step in panel.session.controller.operation_steps:
                tools.setdefault(step.operation_id, base)
    references = {}

    def reference(profile):
        if profile is None:
            return None
        # The table owns each profile throughout this capture. Never reuse
        # a fingerprint across saves, even if the tool ID is unchanged.
        key = id(profile)
        if key not in references:
            prior = prior_refs.get(key)
            inherited = getattr(profile, "_bendseq_bcode_binding", None)
            if prior_session is panel.session and prior is not None and prior[0] is profile:
                references[key] = prior[1]
            elif (prior_session is panel.session and isinstance(inherited, tuple)
                  and inherited[0] is token):
                references[key] = inherited[1]
            else:
                references[key] = tool_reference(profile)
        return references[key].copy()

    rows = {}
    for step in panel.session.controller.operation_steps:
        op = step.operation_id
        if op in tools:
            rows[op] = assignment_row(tools[op], op in panel._operation_overrides, reference=reference)
            if op in getattr(panel, "_automatic_loading", {}):
                rows[op]["automatic_loading"] = panel._automatic_loading[op]
    return rows


def restore(panel, rows, warnings):
    from ..ui.operation_tooling import operation_setup
    from .auto_tooling import _stock_covers_bend, _supported_stock_setups, candidate_setup
    from ..ui.coin3d_machine import restore_clamps
    from ..core.kinematics2d.developer_debug_log import debug_event

    profiles = {}
    checked_refs = set()
    checked_station_refs = set()

    @lru_cache(maxsize=1)
    def clamps():
        config = panel._virtual_clamps()
        try:
            return restore_clamps(config, getattr(panel.tool_library, "library_root", None))
        except (OSError, RuntimeError, ImportError, AttributeError, KeyError, TypeError, ValueError) as exc:
            debug_event("TOOLING_RESTORE_CLAMP_ERROR", detail=str(exc))
            return config

    layout_cache = {}
    station_cache = {}
    manual, automatic = {}, {}
    base = panel.tooling_setup

    def load(ref, kind, mounting=None):
        key = (kind, ref["id"], tuple(sorted(ref.items())))
        if key not in profiles:
            assets = getattr(panel, "_portable_assets", None)
            isolated = assets.resolve(ref, kind) if assets is not None and "binding" in ref else None
            profiles[key] = (isolated if isolated is not None else
                             panel.tool_library.load_tool(ref["id"], kind, use_cache=False))
        profile = profiles[key]
        if mounting is not None:
            profile = oriented_punch(profile, mounting)
        checked = (key, mounting, tuple(sorted(ref.items())))
        if checked not in checked_refs:
            if (profile.validation_status == ValidationStatus.INVALID
                    or not matches_tool_reference(profile, ref)):
                raise ValueError("Missing or modified profile: " + ref["id"])
            checked_refs.add(checked)
        return profile

    for step in panel.session.controller.operation_steps:
        op = step.operation_id
        if op not in rows:
            continue
        row = rows[op]
        # An empty or unavailable pair must not inherit the global defaults.
        empty = type(base)(visible=False, match_active_bend_length=row["virtual"])
        if row["punch"] is None:
            if row["pinned"]:
                manual[op] = UnavailablePair(saved_row=row, match_active_bend_length=row["virtual"])
            else:
                automatic[op] = empty
            continue
        try:
            punch = load(row["punch"], ToolKind.PUNCH, row.get("punch_reversed"))
            die = load(row["die"], ToolKind.DIE)
            length = dist(*panel.session.fold_state.bends[step.bend_id].axis_xyz)
            if "station" in row:
                from ..bcode.stations import compile_station, Station, stock, machine
                layout = Station.from_dict(row["station"])
                station_refs = row.get("station_refs", {})
                if station_refs:
                    # Build stock from the exact selected/isolated profiles,
                    # not a second lookup in the mutable live catalogue.
                    selected = {}
                    for piece in layout.pieces:
                        key = (piece.kind, piece.tool)
                        if key in selected:
                            continue
                        ref = station_refs.get(piece.kind, {}).get(piece.tool)
                        selected[key] = (load(ref, ToolKind(piece.kind.upper())) if ref is not None else
                                         panel.tool_library.load_tool(piece.tool, piece.kind.upper(), use_cache=False))
                    stock_key = tuple(sorted((k, id(v)) for k,v in selected.items()))
                    key = (layout, length, stock_key)
                    if key not in station_cache:
                        if "station_machine" not in layout_cache:
                            layout_cache["station_machine"] = machine(panel)
                        station_cache[key] = compile_station(panel, step, layout,
                            resources=(layout_cache["station_machine"], stock(panel.tool_library, tools=selected.values())))
                else:
                    # Older native plans had no neighbour fingerprints.
                    if "station_resources" not in layout_cache:
                        layout_cache["station_resources"] = machine(panel), stock(panel.tool_library)
                    key = (layout, length)
                    if key not in station_cache:
                        station_cache[key] = compile_station(panel, step, layout,
                                                             resources=layout_cache["station_resources"])
                setup = replace(station_cache[key])
                from ..bcode.tool_references import verify
                if row.get("station_refs"):
                    seen = set()
                    for profile in setup.station_layout.profiles:
                        kind = profile.kind.value.lower()
                        expected = row["station_refs"].get(kind, {}).get(profile.tool_id)
                        if expected is not None and (kind, profile.tool_id) not in seen:
                            check = (id(profile), tuple(sorted(expected.items())))
                            if check not in checked_station_refs:
                                verify(profile, expected)
                                checked_station_refs.add(check)
                            seen.add((kind, profile.tool_id))
                    if seen != {(kind, name) for kind, table in row["station_refs"].items() for name in table}:
                        raise ValueError("Missing station tool binding")
                if (setup.punch.tool_id != punch.tool_id or setup.die.tool_id != die.tool_id or
                        setup.punch.punch_reversed != punch.punch_reversed):
                    raise ValueError("Station profile changed")
            elif "supported_stock" in row:
                saved = row["supported_stock"]
                p_spans, d_spans = (tuple(map(tuple, saved[kind + "_spans_xm"])) for kind in ("punch", "die"))
                setup = next((candidate for candidate in _supported_stock_setups(
                    base, punch, die, length, clamps(), layout_cache)
                    if candidate.station_xm_mm == saved.get("station_xm_mm", 0.)
                    and candidate.punch_section_spans_xm == p_spans
                    and candidate.die_section_spans_xm == d_spans), None)
                if setup is None or not _stock_covers_bend(setup, length):
                    raise ValueError("Saved stock position unavailable; repeat automatic tooling")
            elif row["virtual"]:
                setup = operation_setup(base, punch, die, length, row["length_mm"],
                                        clamps(), die_length=row.get("die_length_mm"))
                verify_punch_layout(setup, row.get("punch_layout"))
                if "punch_layout" not in row and clamps() is not None and not clamps().centres_mm:
                    # Older files only saved the length. With no beam or
                    # clamp row a solid and two end pieces are ambiguous.
                    from ..core.kinematics2d.virtual_segments import cutouts, layout
                    from ..ui.localization import tr
                    stock = layout(punch, setup.active_bend_length_mm, punch=True)
                    if (all(cutouts(stock) or (0, 0)) and
                            abs(sum(n for n, _, _ in stock)-setup.active_bend_length_mm) < 1e-6):
                        raise ValueError(tr("no_punch_supported_by_the_specified_clamps"))
                debug_event("TOOLING_RESTORED", operation=op, pinned=row["pinned"],
                            legacy_layout="punch_layout" not in row, layout=punch_layout(setup),
                            clamp_centres_mm=getattr(clamps(), "centres_mm", ()))
            else:
                setup = candidate_setup(replace(base, match_active_bend_length=False),
                                        punch, die, length, panel._current_clamp_config())
                if setup is None:
                    raise ValueError("Tool assembly unavailable")
            (manual if row["pinned"] else automatic)[op] = setup
        except (ToolingError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            warnings.append(f"{op}: {exc}")
            if row["pinned"]:
                manual[op] = UnavailablePair(saved_row=row, match_active_bend_length=row["virtual"])
            else:
                # Preserve the binding for a later recovery, not an empty row
                # which could silently inherit a newly edited global default.
                automatic[op] = UnavailablePair(saved_row=row, match_active_bend_length=row["virtual"])
    panel._automatic_loading = {op: row["automatic_loading"] for op, row in rows.items()
                                if "automatic_loading" in row}
    panel._operation_overrides = manual
    panel._auto_plan = (panel._tool_plan_key(), automatic, dict(automatic)) if automatic else None
