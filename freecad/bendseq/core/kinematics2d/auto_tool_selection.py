"""Preliminary single-station tooling shortlist; no geometric clearance proof."""
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from .segment_assembly_planner import (validate_inventory, plan_pair_for_bend,
    plan_pair_for_continuous_tools, AssemblyPlanningError)
from .flange_die_check import positive_mm, die_opening_from_metadata
from .gauge_motion_limits import flange_below_opening, nominal_flange_support_mm
from .bending_technology import TechnologyInputs, assess_technology


@dataclass(frozen=True)
class BendRequirement:
    bend_id: str
    length_mm: float
    flange_mm: float | None = None
    thickness_mm: float | None = None
    angle_deg: float | None = None

    def __post_init__(self):
        if not self.bend_id or positive_mm(self.length_mm) is None:
            raise ValueError("Invalid bend requirement")


@dataclass(frozen=True)
class ToolCandidate:
    punch_id: str
    die_id: str
    opening_mm: float | None
    plan: dict
    warnings: tuple[str, ...]
    score: tuple
    status: str = "CANDIDATE_UNVERIFIED"
    punch_reversed: bool | None = None
    technology: dict | None = None


@dataclass(frozen=True)
class SelectionResult:
    candidates: tuple[ToolCandidate, ...]
    rejected: tuple[tuple[str, str, str], ...]
    complete: bool
    examined: int


def shortlist(catalog, bends, clamps, *, required_span_mm=None, allowance_mm=15.0,
              max_results=20, max_pairs=500, budget_s=10.0, cancelled=lambda: False, trace=lambda *a, **k: None,
              technology_inputs=None, ignore_segments=False, continuous_lengths=None,
              continuous_length_mode="PHYSICAL"):
    """Rank common full-coverage segment plans, not bend feasibility.

    A successful plan only proves a candidate inventory/clamp layout. All
    angle, material, force, mounting, pose and collision checks remain pending.
    The time budget is cooperative between planner calls.
    """
    bends = tuple(bends)
    if not bends or max_results < 1 or max_pairs < 1 or not isfinite(budget_s) or budget_s <= 0:
        raise ValueError("Invalid selection input")
    required = max(float(b.length_mm) for b in bends)
    if required_span_mm is not None:
        span = positive_mm(required_span_mm)
        if span is None:
            raise ValueError("Invalid shared stroke span")
        required = max(required, span)
    if not isfinite(allowance_mm) or allowance_mm < 0:
        raise ValueError("Invalid allowance")
    start = monotonic()
    rejected, candidates = [], []
    stock = {}
    continuous_lengths = continuous_lengths or {}
    continuous_length_mode = str(continuous_length_mode or "PHYSICAL").upper()
    if continuous_length_mode not in ("PHYSICAL", "VIRTUAL_ACTIVE_BEND"):
        raise ValueError("Invalid continuous tool length mode")
    if not ignore_segments and continuous_length_mode != "PHYSICAL":
        raise ValueError("Virtual active-bend length requires continuous-length mode")
    for tool in catalog.all_tools():
        key = (tool.kind, tool.tool_id)
        try:
            if not tool.has_sidecar:
                raise AssemblyPlanningError("NO_SIDECAR")
            if ignore_segments:
                length = continuous_lengths.get(key)
                if (isinstance(length, bool) or not isinstance(length, (int, float))
                        or not isfinite(float(length)) or float(length) <= 0):
                    raise AssemblyPlanningError("TOOL_LENGTH_UNAVAILABLE")
                if float(length) + 1e-6 < required:
                    raise AssemblyPlanningError("INSUFFICIENT_TOOL_LENGTH")
                stock[key] = float(length)
            else:
                rows = validate_inventory(tool.metadata.get("segments", []))
                if not rows:
                    raise AssemblyPlanningError("NO_SEGMENT_INVENTORY")
                if sum(row["length_mm"] * row["quantity"] for row in rows) + 1e-6 < required:
                    raise AssemblyPlanningError("INSUFFICIENT_STOCK")
                stock[key] = rows
        except (AssemblyPlanningError, TypeError, ValueError) as exc:
            rejected.append((tool.tool_id if tool.kind == "punch" else "",
                             tool.tool_id if tool.kind == "die" else "", str(exc)))
    trace('INVENTORY_FILTER',
          mode=("VIRTUAL_ACTIVE_BEND_LENGTH" if continuous_length_mode == "VIRTUAL_ACTIVE_BEND"
                else "PHYSICAL_CONTINUOUS_TOOL_LENGTH" if ignore_segments else "SEGMENT_INVENTORY"),
          rejected=tuple(rejected), accepted=tuple(stock),
          accepted_lengths_mm=(
              {f"{kind}:{tool_id}": float(length)
               for (kind, tool_id), length in stock.items()}
              if ignore_segments else {}
          ),
          required_mm=required)
    count = 0
    complete = True
    for punch in catalog.punches:
        p = stock.get(("punch", punch.tool_id))
        if p is None:
            continue
        for die in catalog.dies:
            d = stock.get(("die", die.tool_id))
            if d is None:
                continue
            if count >= max_pairs or monotonic() - start >= budget_s or cancelled():
                complete = False
                break
            count += 1
            pair_started = monotonic()
            trace('PAIR_STARTED', punch=punch.tool_id, die=die.tool_id, required_mm=required)
            opening = die_opening_from_metadata(die.metadata)
            if opening is None:
                reason = "DIE_V_OPENING_UNKNOWN"
                rejected.append((punch.tool_id, die.tool_id, reason))
                trace("DIE_REJECTED_UNKNOWN_OPENING", punch=punch.tool_id,
                      die=die.tool_id, metadata_keys=tuple(sorted(die.metadata)))
                continue
            # A die with an opening wider than the available flat flange
            # cannot support that flange on both shoulders. This is a hard
            # geometric inventory constraint, not a ranking warning.
            short_flanges = tuple(
                (bend.bend_id, positive_mm(bend.flange_mm))
                for bend in bends
                if positive_mm(bend.flange_mm) is not None
                and flange_below_opening(positive_mm(bend.flange_mm), opening)
            )
            if short_flanges:
                reason = "; ".join(
                    f"FLANGE_TOO_SHORT_FOR_DIE:{bend_id}:"
                    f"{flange:.3f}mm<V_HALF_{nominal_flange_support_mm(opening):.3f}mm"
                    for bend_id, flange in short_flanges
                )
                rejected.append((punch.tool_id, die.tool_id, reason))
                trace(
                    "DIE_REJECTED_FLANGE_SUPPORT",
                    punch=punch.tool_id,
                    die=die.tool_id,
                    opening_mm=opening,
                    nominal_min_flange_mm=nominal_flange_support_mm(opening),
                    short_bends=short_flanges,
                    reason=reason,
                )
                continue
            warnings = ["TECHNOLOGY_AND_COLLISIONS_NOT_CHECKED" if technology_inputs is None else "COLLISIONS_NOT_CHECKED"]
            # Missing flange dimensions are not proof of incompatibility.
            # Keep the pair as an explicitly unverified candidate so FAST/2D
            # and the later native 3D review can continue; never silently
            # assume shoulder support or mark this candidate as verified.
            unknown_flanges = tuple(
                bend.bend_id for bend in bends
                if positive_mm(bend.flange_mm) is None
            )
            if unknown_flanges:
                warnings.append("FLANGE_SUPPORT_UNVERIFIED:" + ",".join(unknown_flanges))
                trace("DIE_FLANGE_SUPPORT_UNVERIFIED", punch=punch.tool_id,
                      die=die.tool_id, operations=unknown_flanges,
                      opening_mm=opening)
            if ignore_segments:
                warnings.append(
                    "SEGMENT_INVENTORY_IGNORED_VIRTUAL_ACTIVE_BEND_LENGTH_USED"
                    if continuous_length_mode == "VIRTUAL_ACTIVE_BEND"
                    else "SEGMENT_INVENTORY_IGNORED_PHYSICAL_CONTINUOUS_LENGTH_USED"
                )
            technology = None
            if technology_inputs is not None:
                technology = assess_technology(bends, opening, punch.metadata, die.metadata, technology_inputs)
                trace("TECHNOLOGY_PAIR", punch=punch.tool_id, die=die.tool_id, report=technology)
                warnings.extend(technology["warnings"])
                if technology["blocked"]:
                    rejected.append((punch.tool_id, die.tool_id, "; ".join(technology["blocked"])))
                    continue
            if opening is None:
                warnings.append("V_OPENING_UNKNOWN")
            for bend in bends:
                flange = positive_mm(bend.flange_mm)
                if flange is None:
                    warnings.append("FLANGE_UNKNOWN: " + bend.bend_id)
                elif flange_below_opening(flange, opening):
                    warnings.append("FLANGE_BELOW_HALF_V: " + bend.bend_id)
                trace("FLANGE_SUPPORT", punch=punch.tool_id, die=die.tool_id,
                      operation=bend.bend_id, flange_mm=flange, opening_mm=opening,
                      nominal_min_flange_mm=nominal_flange_support_mm(opening),
                      rule="FLAT_FLANGE_V_HALF", below_support=flange_below_opening(flange, opening))
            try:
                if ignore_segments:
                    plan = plan_pair_for_continuous_tools(
                        stock[("punch", punch.tool_id)], stock[("die", die.tool_id)],
                        required, clamps)
                else:
                    plan = plan_pair_for_bend(p, d, required, clamps,
                                              allowance_mm=allowance_mm, full_coverage=True)
            except (AssemblyPlanningError, ValueError) as exc:
                rejected.append((punch.tool_id, die.tool_id, str(exc)))
                trace('PAIR_ERROR', punch=punch.tool_id, die=die.tool_id, error=str(exc), elapsed_s=monotonic()-pair_started)
                continue
            trace('PAIR_LAYOUT', punch=punch.tool_id, die=die.tool_id, plan=plan, warnings=warnings, elapsed_s=monotonic()-pair_started)
            if plan.get("status") != "ASSEMBLY_CANDIDATE_UNVERIFIED":
                rejected.append((punch.tool_id, die.tool_id, plan.get("status", "UNKNOWN")))
                continue
            score = (len(warnings), len(plan["punch_segments"]) + len(plan["die_segments"]),
                     plan["punch_total_mm"] + plan["die_total_mm"] - 2 * required,
                     punch.tool_id, die.tool_id)
            candidates.append(ToolCandidate(punch.tool_id, die.tool_id, opening, plan,
                                            tuple(warnings), score, technology=technology))
        if not complete:
            break
    trace('INVENTORY_FINISHED', complete=complete, examined=count, rejected=rejected, candidate_count=len(candidates), elapsed_s=monotonic()-start)
    ranked = sorted(candidates, key=lambda candidate: candidate.score)
    # Keep the best candidate for every distinct die before filling remaining
    # slots by score. This prevents a popular die from crowding every other
    # library die out of the per-operation inventory.
    diverse = []
    seen_dies = set()
    for candidate in ranked:
        if candidate.die_id in seen_dies:
            continue
        seen_dies.add(candidate.die_id)
        diverse.append(candidate)
        if len(diverse) >= max_results:
            break
    if len(diverse) < max_results:
        selected = {(item.punch_id, item.die_id) for item in diverse}
        for candidate in ranked:
            key = (candidate.punch_id, candidate.die_id)
            if key in selected:
                continue
            diverse.append(candidate)
            selected.add(key)
            if len(diverse) >= max_results:
                break
    return SelectionResult(tuple(diverse), tuple(rejected), complete, count)
