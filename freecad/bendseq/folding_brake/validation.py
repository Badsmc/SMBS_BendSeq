"""Preliminary, bounded sampled clearance. Never a manufacturing release."""
from dataclasses import dataclass
from time import monotonic
from math import isfinite
from ..core.kinematics2d.native_collision_3d import (
    CollisionClass,check_pair_clearance,compute_aabb_gap,check_solid_validity,
)
from .kinematics import bend_length,cycle,folding_graph,timeline_state
from .segments import validate_layout,candidates
from .geometry import Geometry,effective_profile
from .diagnostics import enabled, emit, pose_data, report_data, layout_data, operation_data, trace_validation

# Explicit failure states: insufficient capacity, unknown capacity,
# native errors, cancellation, timeout and collision remain distinct.
@dataclass(frozen=True)
class Finding:
    code: str
    phase: str = ""
    angle_deg: float = 0.
    component: str = ""
    volume_mm3: float = 0.
    pose: object = None  # exact sampled pose, not inferred from bend angle


@dataclass(frozen=True)
class Report:
    status: str
    findings: tuple = ()
    samples: int = 0

    @property
    def candidate(self):
        return self.status in ("SAMPLED_CLEAR","UNVERIFIED")


def limits(session,steps,index,profile,layout,material,graph=None,prior_layouts=None):
    profile=effective_profile(profile,layout)
    state=timeline_state(session,steps,index,layout,graph,prior_layouts)
    op=steps[index]
    bend=state.bends[op.bend_id]
    zone=bend.bend_zone
    results=[]
    if profile.geometry_estimated:
        results.append(Finding("REFERENCE_GEOMETRY"))
    # Interleaved pre-bends carry a forming-side dependency. Do not claim
    # clearance when the previous partial forming setup is unknown, or
    # when continuing an already partially formed bend from its other side.
    last={}
    for previous in steps[:index]:last[previous.bend_id]=previous
    if any(abs(previous.target_angle_deg)<abs(state.bends[bid].angle_deg)-1e-8 and
           previous.operation_id not in (prior_layouts or {}) for bid,previous in last.items()):
        results.append(Finding("PREBEND_UNVERIFIED"))
    if state.angles[op.bend_id] and zone.leading_rest:
        results.append(Finding("PREBEND_SIDE"))
    if abs(op.target_angle_deg)>profile.max_angle_deg:
        results.append(Finding("ANGLE_LIMIT"))
    if zone.inner_radius_mm+1e-6<profile.nose_radius_mm:
        results.append(Finding("RADIUS_LIMIT"))
    if material.strip().casefold()!=profile.capacity_material.strip().casefold():
        results.append(Finding("MATERIAL_UNVERIFIED"))
    elif zone.thickness_mm>profile.max_thickness_mm+1e-6:
        results.append(Finding("THICKNESS_LIMIT"))
    side=1 if bend.moving_left else -1
    def extent(pid,sign):
        values=[zone.signed_offset(v)*side*sign-zone.half_width_mm
                for v in session.panel_vertices_xy[pid]]
        return max(values) if values else 0.
    if extent(bend.fixed_panel,-1)<profile.min_grip_mm-1e-6:
        results.append(Finding("GRIP_LIMIT"))
    if extent(bend.moving_panel,1)<profile.min_flange_mm-1e-6:
        results.append(Finding("FLANGE_LIMIT"))
    return tuple(results)


def _potential(a,b):
    # Positive-volume overlap can't occur for separated AABBs. Exact kernel
    # is still used for overlapping or touching boxes.
    gap=compute_aabb_gap(a.BoundBox,b.BoundBox)
    return gap is None or gap<=1e-7


def _pair(a,b,names,pose,*,frame_contact=False,validity=None):
    if not _potential(a,b):
        return None
    # The same exact shape can meet multiple other components within
    # one synchronous sampled pose. Check validity once per object.
    def shared(shape,label):
        if validity is None:return None
        entry=validity.get(id(shape))
        if entry is None or entry[0] is not shape:
            entry=(shape,check_solid_validity(shape,label))
            validity[id(shape)]=entry
        return entry
    r=check_pair_clearance(a,b,near_tolerance_mm=0.,volume_tolerance_mm3=1e-4,
                           _shared_shape_a_check=shared(a,"shape_a"),
                           _shared_shape_b_check=shared(b,"shape_b"))
    if r.status==CollisionClass.PENETRATION:
        return Finding("COLLISION",pose.phase,pose.angle_deg,names,r.overlap_volume_mm3,pose)
    if r.status in (CollisionClass.INVALID_GEOMETRY,CollisionClass.MISSING_EVIDENCE):
        return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,names,pose=pose)
    if frame_contact and r.status==CollisionClass.TOUCHING:
        return Finding("FRAME_CONTACT",pose.phase,pose.angle_deg,names,pose=pose)
    if r.status not in (CollisionClass.CLEAR,CollisionClass.NEAR_CONTACT,CollisionClass.TOUCHING):
        return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,names,pose=pose)
    return None


@dataclass(frozen=True)
class _ExtrudedRejection:
    """Positive overlap of a whole component with an X-uniform machine prism.

    The stored proof is useful only within one search and one loading side.
    Shifting the whole component within that same prism's X span preserves
    its exact overlap. Never reuse proof for fingers, frame or self-collision.
    """
    report: Report
    component_x: tuple
    machine_x: tuple
    part_x: float

    def applies(self,layout):
        shift=layout.part_x_mm-self.part_x
        lo,hi=self.component_x
        ml,mh=self.machine_x
        return ml+1e-7 <= lo+shift and hi+shift <= mh-1e-7


@trace_validation("SCREEN")
def screen(session,steps,index,profile,layout,material,*,seconds=20.,deadline=None,
           cancelled=lambda:False,progress=lambda n,total:None,graph=None,step_deg=5.,prior_layouts=None,
           rejection_proofs=None,reuse_static=True,diagnose_geometry=False):
    if not isfinite(step_deg) or not 1<=step_deg<=10:
        raise ValueError("Invalid folding sample step")
    graph=graph or folding_graph(session.graph)
    try:
        validate_layout(profile,layout,bend_length(session,steps[index].bend_id))
        constraints=limits(session,steps,index,profile,layout,material,graph,prior_layouts)
    except (ValueError,TypeError,KeyError) as exc:
        if enabled():emit("SCREEN_INVALID_LAYOUT",error=str(exc),**operation_data(steps,index))
        return Report("BLOCKED",(Finding("LAYOUT_INVALID"),))
    warnings = ("MATERIAL_UNVERIFIED", "PREBEND_UNVERIFIED", "REFERENCE_GEOMETRY")
    blockers = tuple(f for f in constraints if f.code not in warnings)
    # Diagnostic-only Mesh may examine a physically blocked part's displayed
    # geometry. Keep production/Auto strict and retain all capacity blockers.
    if blockers and (not diagnose_geometry or any(f.code not in ("GRIP_LIMIT", "FLANGE_LIMIT") for f in blockers)):
        return Report("BLOCKED",constraints)
    if deadline is None:
        deadline=monotonic()+max(.01,seconds)
    n=0
    def stop():
        if cancelled():return "CANCELLED"
        if monotonic()>=deadline:return "TIME_LIMIT"
        return None
    try:
        g=Geometry(session,steps,index,profile,layout,graph,prior_layouts)
        poses=cycle(g.start,g.target,profile.clamp_opening_mm,step_deg)
        previous_clear=set()
        for pose in poses:
            code=stop()
            if code:return Report(code,constraints,n)
            sheet,machine=g.at(pose)
            if enabled():emit("SCREEN_SAMPLE",sample=n+1,total=len(poses),pose=pose_data(pose),**operation_data(steps,index))
            # Within a single job/profile/layout the exact component CAD is
            # determined by these full (not rounded) kinematic inputs.
            # Static pairs can preserve an already checked clear verdict; all
            # changed poses and all previously blocked pairs invoke OCC.
            signature={}
            for name,shape in sheet:
                if name.startswith("bend_zone:"):
                    bend=g.state.bends[name.split(":",1)[1]]
                    signature[id(shape)]=("sheet",name,bend.bend_zone,bend.moving_left,
                                     g.state.angles[bend.bend_id],g.state.transforms[bend.fixed_panel])
                else:signature[id(shape)]=("sheet",name,g.state.transforms[name])
            for name,shape in machine:
                signature[id(shape)]=("machine",name,pose.leaf_angle_deg if name=="folding_leaf" else
                                 pose.clamp_lift_mm if name.startswith("finger:") or name=="clamp_beam" else 0.)
            current_clear=set()
            validity={}
            def pair(name,a,other,b,*,frame_contact=False):
                key=(signature[id(a)],signature[id(b)],frame_contact)
                if reuse_static and key in previous_clear:
                    current_clear.add(key);return None
                finding=_pair(a,b,name+" / "+other,pose,frame_contact=frame_contact,validity=validity)
                if finding is None and reuse_static:current_clear.add(key)
                return finding
            # Check every sheet component against the machine, including
            # already formed flanges on both sides. No end-zone exceptions.
            for i,(name,shape) in enumerate(sheet):
                for other,solid in (*sheet[i+1:],*machine):
                    code=stop()
                    if code:return Report(code,constraints,n)
                    f=pair(name,shape,other,solid,frame_contact=other.startswith("frame"))
                    if f:
                        status="COLLISION" if f.code in ("COLLISION","FRAME_CONTACT") else "BLOCKED" if blockers else "UNVERIFIED"
                        report=Report(status,constraints+(f,),n+1)
                        if (rejection_proofs is not None and f.code=="COLLISION"
                                and other in ("bed","clamp_beam","folding_leaf")):
                            a,b=shape.BoundBox,solid.BoundBox
                            # The three machine solids are extruded uniformly
                            # along X, including rotation of the leaf about X.
                            proof=_ExtrudedRejection(report,(a.XMin,a.XMax),
                                                    (b.XMin,b.XMax),layout.part_x_mm)
                            if proof.applies(layout):rejection_proofs.append(proof)
                        return report
            # A rotating leaf must also clear the fixed machine itself.
            leaf=next(shape for name,shape in machine if name=="folding_leaf")
            for name,shape in machine:
                if name=="folding_leaf":continue
                code=stop()
                if code:return Report(code,constraints,n)
                f=pair("folding_leaf",leaf,name,shape)
                if f:
                    status="COLLISION" if f.code=="COLLISION" else "BLOCKED" if blockers else "UNVERIFIED"
                    return Report(status,constraints+(f,),n+1)
            previous_clear=current_clear
            n+=1
            progress(n,len(poses))
        if stop():return Report(stop(),constraints,n)
    except (RuntimeError,ValueError,TypeError,AttributeError,ImportError) as exc:
        if enabled():
            from traceback import format_exc
            emit("SCREEN_GEOMETRY_ERROR",error=str(exc),traceback=format_exc(),samples=n,**operation_data(steps,index))
        return Report("BLOCKED" if blockers else "UNVERIFIED",constraints+(Finding("GEOMETRY_UNVERIFIED"),),n)
    return Report("BLOCKED" if blockers else "UNVERIFIED" if constraints else "SAMPLED_CLEAR",constraints,n)


@trace_validation("AUTO")
def auto_layout(session,steps,index,profile,material,*,seconds=30.,cancelled=lambda:False,
                progress=lambda n,total:None,step_deg=5.,prior_layouts=None,tools=(),weights=None):
    if tools or weights is not None:
        return _library_auto(session,steps,index,profile,material,tuple(tools),seconds=seconds,
                             cancelled=cancelled,progress=progress,step_deg=step_deg,prior_layouts=prior_layouts,weights=weights)
    deadline=monotonic()+seconds
    graph=folding_graph(session.graph)
    length=bend_length(session,steps[index].bend_id)
    last=Report("BLOCKED",(Finding("NO_FINGERS"),))
    representative=None
    try:
        for opposite in (False,True):
            proofs=[]  # orientation and preceding steps fixed within this loop
            for layout in candidates(profile,length,opposite):
                if cancelled():return None,Report("CANCELLED")
                if monotonic()>=deadline:return None,Report("TIME_LIMIT")
                proof=next((x for x in proofs if x.applies(layout)),None)
                report=proof.report if proof is not None else screen(
                    session,steps,index,profile,layout,material,deadline=deadline,
                    cancelled=cancelled,progress=progress,graph=graph,step_deg=step_deg,
                    prior_layouts=prior_layouts,rejection_proofs=proofs)
                if enabled():emit("AUTO_CANDIDATE",layout=layout_data(layout),reused_proof=proof is not None,
                                  report=report_data(report),**operation_data(steps,index))
                if report.status=="SAMPLED_CLEAR":
                    return layout,report
                if report.status=="UNVERIFIED" and report.samples and all(
                        f.code in ("MATERIAL_UNVERIFIED","PREBEND_UNVERIFIED","REFERENCE_GEOMETRY") for f in report.findings):
                    # Geometry tested to completion, but capacity unverified.
                    return layout,report
                if report.status in ("TIME_LIMIT","CANCELLED"):
                    return None,report
                if representative is None and report.status in ("COLLISION","UNVERIFIED"):
                    representative=report
                last=report
    except ValueError as exc:
        if enabled():emit("AUTO_SEARCH_ERROR",error=str(exc),**operation_data(steps,index))
        return None,Report("TIME_LIMIT",(Finding("SEARCH_LIMIT"),))
    # A finite set of station offsets cannot prove that every possible
    # setup is impossible. Retain the last concrete collision as evidence.
    if representative is not None:
        # Prefer the first (central, shortest-inventory) concrete rejection to
        # an incidental boundary contact at the final extreme trial offset.
        return None,Report("UNVERIFIED",representative.findings+(Finding("SEARCH_LIMIT"),),representative.samples)
    return None,last

def _library_auto(session,steps,index,profile,material,tools,*,seconds,cancelled,
                  progress,step_deg,prior_layouts,weights=None):
    """Round-robin independent tool/orientation families under one time limit.

    A tool without feasible stock never masks another tool. No rejection
    proof crosses tool or loading-side identities. A timed-out candidate is
    unresolved, never clear; exact native calls may overrun a soft deadline.
    """
    deadline=monotonic()+seconds
    graph=folding_graph(session.graph)
    length=bend_length(session,steps[index].bend_id)
    families=[]
    # A nonempty user library is actual selected inventory; never substitute
    # the machine-profile example stock for it. Stable ordering is independent
    # of the active bend assignment. Try each tool in the normal orientation
    # before trying opposite loadings.
    ordered=tuple(sorted(tools,key=lambda t:(t.name.casefold(),t.id))) or (None,)
    previous=(prior_layouts or {}).get(steps[index-1].operation_id) if index and weights else None
    for opposite in (False,True):
        for tool in ordered:
            stock=tool.stock if tool else profile.stock
            if not any(s.length_mm<=profile.width_mm for s in stock):continue
            families.append((iter(candidates(profile,length,opposite,tool=tool,
                                              previous=previous,weights=weights)),[]))
    fallback=None
    representative=None
    last=Report("BLOCKED",(Finding("NO_FINGERS"),))
    incomplete=False
    timed_out=None
    while families:
        if cancelled():return None,Report("CANCELLED")
        if monotonic()>=deadline:
            incomplete=True;break
        remaining=[]
        # Rank the next proposal of every family, retaining independent proofs
        # and a time slice for each tool and clamping side.
        proposals=[]
        for rows,proofs in families:
            if cancelled():return None,Report("CANCELLED")
            if monotonic()>=deadline:
                incomplete=True;break
            try:
                layout=next(rows)
            except StopIteration:
                continue
            except ValueError as exc:
                incomplete=True
                if enabled():emit("AUTO_SEARCH_ERROR",error=str(exc),**operation_data(steps,index))
                continue
            proposals.append((layout,rows,proofs))
        if weights:
            from .priorities import cost
            proposals.sort(key=lambda row:cost(row[0],previous,weights))
        for ordinal,(layout,rows,proofs) in enumerate(proposals):
            if cancelled():return None,Report("CANCELLED")
            now=monotonic()
            if now>=deadline:
                incomplete=True;break
            # Reserve at least one turn for every other family rather than
            # allowing the first expensive geometry to consume all time.
            count=len(remaining)+len(proposals)-ordinal
            candidate_end=min(deadline,now+max(2.5,(deadline-now)/max(1,count)))
            proof=next((x for x in proofs if x.applies(layout)),None)
            report=proof.report if proof is not None else screen(
                session,steps,index,profile,layout,material,deadline=candidate_end,
                cancelled=cancelled,progress=progress,graph=graph,step_deg=step_deg,
                prior_layouts=prior_layouts,rejection_proofs=proofs)
            if enabled():emit("AUTO_CANDIDATE",layout=layout_data(layout),reused_proof=proof is not None,
                              report=report_data(report),**operation_data(steps,index))
            if report.status=="SAMPLED_CLEAR":return layout,report
            if report.status=="CANCELLED":return None,report
            if report.status=="UNVERIFIED" and report.samples and all(
                    f.code in ("MATERIAL_UNVERIFIED","PREBEND_UNVERIFIED","REFERENCE_GEOMETRY") for f in report.findings):
                if fallback is None:fallback=(layout,report)
                if (profile.geometry_estimated or (tools and all(t.geometry_estimated for t in tools)) or
                    material.strip().casefold()!=profile.capacity_material.strip().casefold()):
                    # In these circumstances every candidate necessarily
                    # carries a machine/material warning; no clear verdict
                    # can be achieved by trying an arbitrary other stock.
                    return layout,report
                # A fully sampled but unverified candidate is useful as a
                # fallback, yet a measured clear alternative may exist.
                continue
            if report.status=="TIME_LIMIT":
                incomplete=True
                if timed_out is None:timed_out=report
            if representative is None and report.status in ("COLLISION","UNVERIFIED"):representative=report
            last=report
            remaining.append((rows,proofs))
        else:
            families=remaining
            continue
        break
    if fallback is not None:return fallback
    if incomplete:
        timed_out=timed_out or Report("TIME_LIMIT")
        return None,Report("TIME_LIMIT",timed_out.findings+(Finding("SEARCH_LIMIT"),),timed_out.samples)
    if representative is not None:
        return None,Report("UNVERIFIED",representative.findings+(Finding("SEARCH_LIMIT"),),representative.samples)
    return None,last
