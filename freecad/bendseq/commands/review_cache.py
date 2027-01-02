"""Bounded session-local reviewed cycles and their two-ended outgoing links."""
from copy import deepcopy
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Saved:
    identity: object
    link: object
    path: object
    motion: tuple
    findings: tuple
    conditional: tuple
    slivers: tuple
    negatives: int


def links(keys, lift):
    """The last operation owns withdrawal. Every other row owns i -> i+1."""
    names = tuple(keys)
    return {name:(lift,keys[name],keys[names[i+1]] if i+1<len(names) else None)
            for i,name in enumerate(names)}


def _full_scope(panel,keys):
    # A selected prefix still has an unchecked neighbour, not a withdrawal.
    controller = getattr(panel.session,"controller",None)
    return len(keys)==len(getattr(controller,"operation_steps",keys))


# Bound the total retained native witness records, not versions per operation.
_MAX_ROWS = 64


def _records(rows):
    # Empty dictionaries are also used by the existing cache reset paths.
    return tuple(rows.items()) if isinstance(rows,dict) else tuple(rows)


def _scope(identity):
    # Both production identities begin with the immutable source/configuration
    # base. Do not retain native geometry for a different source generation.
    return identity[0] if isinstance(identity,tuple) and identity else None


def _matching_version(rows,key,identity,route,identity_link):
    """Prefer the exact two-ended route even over a newer cycle-only record."""
    fallback = None
    for op,row in _records(rows):
        if op != key:
            continue
        actual,link = identity_link(row)
        if actual != identity:
            continue
        if link == route:
            return row,True
        if fallback is None:
            fallback = row
    return (fallback,False) if fallback is not None else None


def _retain_versions(new,previous,identity_link):
    """Current results win; preserve exact earlier versions within one cap.

    Compare identity values instead of native shapes or Python object hashes.
    Keeping current rows first also preserves the existing cap behavior on
    programs exceeding 64 operations. Older rows are ordered by recent use.
    """
    new = tuple(new)
    if not new:
        return ()
    scope = _scope(identity_link(new[0][1])[0])
    kept = []
    for key,row in (*new,*_records(previous)):
        identity,route = identity_link(row)
        if _scope(identity)!=scope:
            continue
        if any(key==op and identity_link(old)==(identity,route) for op,old in kept):
            continue
        kept.append((key,row))
        if len(kept)>=_MAX_ROWS:
            break
    return tuple(kept)


def _saved_identity(row):
    return row.identity,row.link


def matching(panel,keys,lift):
    owner,rows = vars(panel).get("_press_reviews",(None,{}))
    if owner is not panel.session or not _full_scope(panel,keys):
        return {}
    routes = links(keys,lift)
    result = {}
    for key in keys:
        match = _matching_version(rows,key,keys[key],routes[key],_saved_identity)
        if match is not None:
            result[key] = match
    return result


def remember(panel,keys,observer,report):
    """Publish only after source, configuration and cancellation guards pass."""
    if not keys or not _full_scope(panel,keys) or report["pending"] or report["reason"]:
        return
    routes = links(keys,observer.lift)
    rows = {}
    excluded = {h["operation"] for h in report["unresolved"] if not h.get("trajectory")}
    for op in report["completed"]:
        path = observer.results.get(op)
        motion = report["motion_samples"].get(op,())
        if (op not in keys or op in excluded or not path or path.warnings or not motion
                or motion[-1]["phase"]!="RETRACT" or motion[-1]["fraction"]!=1):
            continue
        def select(field):
            return tuple(deepcopy(h) for h in report[field]
                         if h["operation"]==op and not h.get("trajectory"))
        # Retain the same bounded witnesses the viewer already owns. Never
        # reconstruct a positive hit from just an operation status.
        rows[op] = Saved(keys[op],routes[op],path,tuple(deepcopy(motion)),
                         select("findings"),select("conditional_findings"),
                         select("forming_contact_slivers"),observer.negatives.get(op,0))
        if len(rows)>=64:
            break
    owner,prior = vars(panel).get("_press_reviews",(None,{}))
    # A newly failed row must not be hidden by an earlier result with the
    # same inputs. Other physical configurations can still be revisited.
    prior = tuple((op,row) for op,row in _records(prior)
                  if op not in keys or op in rows or row.identity!=keys[op]) if owner is panel.session else ()
    panel._press_reviews = panel.session,_retain_versions(rows.items(),prior,_saved_identity)


def replay_cycle(result,saved):
    """Keep initial loading in result. Drop the old inter-operation route."""
    phases = ("APPROACH","BENDING","RETRACT")
    result.samples += len(saved.motion)
    result.witnesses.update((k,v) for k,v in saved.path.witnesses.items() if k[0] in phases)
    result.contacts.update((k,v) for k,v in saved.path.contacts.items() if k[0] in phases)


def fold_keys(mode,steps,base):
    """Earlier tooling matters to the sheet only for unfinished arcs."""
    from .collision_identity import _frozen
    from ..bcode.generator import signature
    from ..core.kinematics2d.native_bend_solid_3d import NATIVE_BEND_ZONE_MODEL
    base = (base,signature(mode.session),_frozen(mode.profile),mode.virtual,NATIVE_BEND_ZONE_MODEL)
    from hashlib import sha256
    prefix = sha256()
    sides = {}
    keys = {}
    for step in steps:
        key = step.operation_id
        layout = mode.layouts.get(key)
        prefix.update(repr((key,step.bend_id,step.kind,float(step.target_angle_deg))).encode())
        keys[key] = (base,prefix.digest(),tuple(sorted(sides.items())),_frozen(layout))
        if abs(step.target_angle_deg)<abs(mode.session.fold_state.bends[step.bend_id].angle_deg)-1e-8:
            sides[step.bend_id] = None if layout is None else layout.opposite
        else:
            sides.pop(step.bend_id,None)
    return keys


def clone_report(report):
    """The passage appends to a result, never to its saved cycle."""
    path = report.trajectory
    if path is None:
        return report
    return replace(report,trajectory=replace(path,warnings=list(path.warnings),
                   witnesses=dict(path.witnesses),contacts=dict(path.contacts),
                   blocked_pairs=set(path.blocked_pairs)))


def _complete_cycle(report):
    """Model/stock warnings survive reuse. Failed or partial geometry does not."""
    if not report or not report.samples:
        return False
    if report.status=="COLLISION":
        return any(f.pose is not None and f.code in ("COLLISION","FRAME_CONTACT")
                   for f in report.findings)
    if report.status not in ("UNVERIFIED","SAMPLED_CLEAR"):
        return False
    return not any(f.code in ("GEOMETRY_UNVERIFIED","PREBEND_UNVERIFIED")
                   for f in report.findings)


def _fold_identity(row):
    return row[0],row[2]


class FoldReview:
    """Keep immutable pre-passage reports separately from the combined ones."""
    def __init__(self,mode,indices,base,lift,*,reference=False):
        self.mode = mode
        self.indices = tuple(indices)
        self.keys = fold_keys(mode,mode.steps,base)
        self.routes = links(self.keys,lift)
        self.cycle = {}
        self.final = {}
        self.recheck = []
        self.passages = []
        if reference:
            mode._fold_reviews = {}
        self.prior = getattr(mode,"_fold_reviews",{})
        for i in self.indices:
            key = mode.steps[i].operation_id
            matched = _matching_version(self.prior,key,self.keys[key],self.routes[key],_fold_identity)
            if matched:
                row,route_valid = matched
                self.cycle[key] = row[1]
                if route_valid and row[3] is not None:
                    self.final[key] = row[3]
            else:
                self.recheck.append(i)
            if key not in self.final:
                self.passages.append(i)

    def start(self):
        for key,report in self.cycle.items():
            self.mode.reports[key] = clone_report(self.final.get(key,report))
            self.mode.rejected.pop(key,None)

    def capture(self):
        for i in self.recheck:
            key = self.mode.steps[i].operation_id
            report = self.mode.reports.get(key)
            if _complete_cycle(report):
                self.cycle[key] = clone_report(report)

    def commit(self):
        # A passage can fail even after a completed forming cycle. Never
        # promote such a passage to complete or overwrite the cycle with it.
        rows = {}
        for key,body in self.cycle.items():
            final = self.mode.reports.get(key)
            if final is None or final.status in ("TIME_LIMIT","CANCELLED","BLOCKED"):
                continue
            if final.trajectory and final.trajectory.warnings:
                final = None
            rows[key] = (self.keys[key],body,self.routes[key],final)
            if len(rows)>=64:
                break
        attempted = {self.mode.steps[i].operation_id for i in self.indices}
        prior = tuple((key,row) for key,row in _records(self.prior)
                      if key not in attempted or key in rows or row[0]!=self.keys[key])
        self.mode._fold_reviews = _retain_versions(rows.items(),prior,_fold_identity)
