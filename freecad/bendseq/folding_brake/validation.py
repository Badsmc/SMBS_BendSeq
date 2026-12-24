"""Preliminary, bounded sampled clearance. Never a manufacturing release."""
from dataclasses import dataclass
from time import monotonic
from math import isfinite
from ..core.kinematics2d.native_collision_3d import (
    CollisionClass,check_pair_clearance,compute_aabb_gap,
)
from .kinematics import bend_length,cycle,folding_graph,timeline_state
from .segments import validate_layout,candidates
from .geometry import Geometry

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


def _pair(a,b,names,pose,*,frame_contact=False):
    if not _potential(a,b):
        return None
    r=check_pair_clearance(a,b,near_tolerance_mm=0.,volume_tolerance_mm3=1e-4)
    if r.status==CollisionClass.PENETRATION:
        return Finding("COLLISION",pose.phase,pose.angle_deg,names,r.overlap_volume_mm3,pose)
    if r.status in (CollisionClass.INVALID_GEOMETRY,CollisionClass.MISSING_EVIDENCE):
        return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,names,pose=pose)
    if frame_contact and r.status==CollisionClass.TOUCHING:
        return Finding("FRAME_CONTACT",pose.phase,pose.angle_deg,names,pose=pose)
    if r.status not in (CollisionClass.CLEAR,CollisionClass.NEAR_CONTACT,CollisionClass.TOUCHING):
        return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,names,pose=pose)
    return None


def screen(session,steps,index,profile,layout,material,*,seconds=20.,deadline=None,
           cancelled=lambda:False,progress=lambda n,total:None,graph=None,step_deg=5.,prior_layouts=None):
    if not isfinite(step_deg) or not 1<=step_deg<=10:
        raise ValueError("Invalid folding sample step")
    graph=graph or folding_graph(session.graph)
    try:
        validate_layout(profile,layout,bend_length(session,steps[index].bend_id))
        constraints=limits(session,steps,index,profile,layout,material,graph,prior_layouts)
    except (ValueError,TypeError,KeyError):
        return Report("BLOCKED",(Finding("LAYOUT_INVALID"),))
    if any(f.code not in ("MATERIAL_UNVERIFIED","PREBEND_UNVERIFIED","REFERENCE_GEOMETRY") for f in constraints):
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
        for pose in poses:
            code=stop()
            if code:return Report(code,constraints,n)
            sheet,machine=g.at(pose)
            # Check every sheet component against the machine, including
            # already formed flanges on both sides. No end-zone exceptions.
            for i,(name,shape) in enumerate(sheet):
                for other,solid in (*sheet[i+1:],*machine):
                    code=stop()
                    if code:return Report(code,constraints,n)
                    f=_pair(shape,solid,name+" / "+other,pose,frame_contact=other.startswith("frame"))
                    if f:
                        status="COLLISION" if f.code in ("COLLISION","FRAME_CONTACT") else "UNVERIFIED"
                        return Report(status,constraints+(f,),n+1)
            # A rotating leaf must also clear the fixed machine itself.
            leaf=next(shape for name,shape in machine if name=="folding_leaf")
            for name,shape in machine:
                if name=="folding_leaf":continue
                code=stop()
                if code:return Report(code,constraints,n)
                f=_pair(leaf,shape,"folding_leaf / "+name,pose)
                if f:
                    status="COLLISION" if f.code=="COLLISION" else "UNVERIFIED"
                    return Report(status,constraints+(f,),n+1)
            n+=1
            progress(n,len(poses))
        if stop():return Report(stop(),constraints,n)
    except (RuntimeError,ValueError,TypeError,AttributeError,ImportError):
        return Report("UNVERIFIED",constraints+(Finding("GEOMETRY_UNVERIFIED"),),n)
    return Report("UNVERIFIED" if constraints else "SAMPLED_CLEAR",constraints,n)


def auto_layout(session,steps,index,profile,material,*,seconds=30.,cancelled=lambda:False,
                progress=lambda n,total:None,step_deg=5.,prior_layouts=None):
    deadline=monotonic()+seconds
    graph=folding_graph(session.graph)
    length=bend_length(session,steps[index].bend_id)
    last=Report("BLOCKED",(Finding("NO_FINGERS"),))
    try:
        for opposite in (False,True):
            for layout in candidates(profile,length,opposite):
                if cancelled():return None,Report("CANCELLED")
                if monotonic()>=deadline:return None,Report("TIME_LIMIT")
                report=screen(session,steps,index,profile,layout,material,deadline=deadline,
                              cancelled=cancelled,progress=progress,graph=graph,step_deg=step_deg,prior_layouts=prior_layouts)
                if report.status=="SAMPLED_CLEAR":
                    return layout,report
                if report.status=="UNVERIFIED" and report.samples and all(
                        f.code in ("MATERIAL_UNVERIFIED","PREBEND_UNVERIFIED","REFERENCE_GEOMETRY") for f in report.findings):
                    # Geometry tested to completion, but capacity unverified.
                    return layout,report
                if report.status in ("TIME_LIMIT","CANCELLED"):
                    return None,report
                last=report
    except ValueError:
        return None,Report("TIME_LIMIT",(Finding("SEARCH_LIMIT"),))
    # A finite set of station offsets cannot prove that every possible
    # setup is impossible. Retain the last concrete collision as evidence.
    if last.status in ("COLLISION","UNVERIFIED"):
        return None,Report("UNVERIFIED",last.findings+(Finding("SEARCH_LIMIT"),),last.samples)
    return None,last
