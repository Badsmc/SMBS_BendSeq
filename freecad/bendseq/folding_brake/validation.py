"""Preliminary, bounded sampled clearance. Never a manufacturing release."""
from dataclasses import dataclass,field,replace
from collections import OrderedDict
from time import monotonic
from math import isfinite
from ..core.kinematics2d.native_collision_3d import (
    CollisionClass,check_pair_clearance,compute_aabb_gap,check_solid_validity,
    _evaluate_common_volume,
)
from ..core.kinematics2d.numeric_job import JobCancelled
from .kinematics import bend_length,cycle,folding_graph,timeline_state
from .segments import validate_layout,candidates
from .geometry import Geometry,effective_profile
from .collision_bounds import bounds,separated,contains,face_tree,proven_separate,oriented,slab_proof
from .diagnostics import enabled, emit, pose_data, report_data, layout_data, operation_data, trace_validation

_WARNINGS = ("VIRTUAL_TOOLING", "PREBEND_UNVERIFIED", "REFERENCE_GEOMETRY",
             "INTERRUPTED_BEND_GEOMETRY")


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
    available_mm: float = None
    required_mm: float = None
    overlap_bbox_mm: tuple = field(default=None,compare=False)  # exact Common bounds


@dataclass(frozen=True)
class Report:
    status: str
    findings: tuple = ()
    samples: int = 0
    # Diagnostic examples from rejected automatic tool/loading families.
    # They are not evidence of collision for the committed layout.
    trials: tuple = field(default=(), compare=False)

    poses: tuple = field(default=(),compare=False,repr=False)
    trajectory: object = field(default=None,compare=False,repr=False)

    @property
    def candidate(self):
        return self.status in ("SAMPLED_CLEAR","UNVERIFIED")


def _flat_reach(session,state,bend,panel,sign):
    """Straight connected material from the active tangent.

    Include another panel only if the connecting bend is still flat and
    the complete active span is covered by both rectangular panels and the
    connecting zone. Complex outlines keep the original local reach;
    do not infer missing material from their bounding boxes.
    """
    zone=bend.bend_zone
    side=1 if bend.moving_left else -1
    ox,oy=zone.origin_xy
    ux,uy=zone.axis_dir_xy
    length=bend_length(session,bend.bend_id)
    margin=1e-6
    def coords(v):
        return ((v[0]-ox)*ux+(v[1]-oy)*uy,
                zone.signed_offset(v)*side*sign-zone.half_width_mm)
    # Exact area check for native faces rejects even interior cut-outs.
    build=getattr(session,"panel_build",None)
    faces=dict((p.panel_id,f) for p,f in zip(getattr(build,"panels",()),getattr(build,"panel_faces",())))
    zone_faces=dict((z.bend_id,f) for z,f in zip(getattr(build,"bend_zones",()),getattr(build,"bend_zone_faces",())))
    def interval(pid):
        points=tuple(coords(v) for v in session.panel_vertices_xy[pid])
        if len(points)<4:return None
        xs,ds=zip(*points)
        x0,x1,d0,d1=min(xs),max(xs),min(ds),max(ds)
        if x0>margin or x1<length-margin or d0< -margin:return None
        area=(x1-x0)*(d1-d0)
        if area<=0:return None
        polygon=abs(sum(a[0]*b[1]-a[1]*b[0] for a,b in zip(points,points[1:]+points[:1])))*.5
        tol=max(1e-8,area*1e-10)
        if abs(polygon-area)>tol:return None
        if pid in faces and abs(float(faces[pid].Area)-area)>tol:return None
        return d0,d1
    local=max((coords(v)[1] for v in session.panel_vertices_xy[panel]),default=0.)
    direct=interval(panel)
    if direct is None or direct[0]>margin:return max(0.,local)
    intervals=[direct]
    seen={panel}
    queue=[panel]
    for pid in queue:
        for neighbor,edge in session.graph.adj[pid]:
            if neighbor in seen or edge.bend_id==bend.bend_id or abs(state.angles[edge.bend_id])>1e-9:continue
            other=interval(neighbor)
            z=edge.bend_zone
            if other is None or z is None:continue
            vx,vy=z.axis_dir_xy
            if abs(ux*vy-uy*vx)>1e-9:continue
            x0,x1=sorted(coords(v)[0] for v in z.axis_xy)
            if x0>margin or x1<length-margin:continue
            if faces:
                # The native zone must really contain the connecting strip;
                # a notch or interrupted bend is not a continuous bridge.
                face=zone_faces.get(edge.bend_id)
                expected=(x1-x0)*2*z.half_width_mm
                if face is None or abs(float(face.Area)-expected)>max(1e-8,expected*1e-10):continue
            d=coords(z.axis_xy[0])[1]
            bridge=(d-z.half_width_mm,d+z.half_width_mm)
            # Do not bridge a geometric gap that was not represented by
            # this unformed bend zone.
            here=interval(pid)
            if any(max(a[0],bridge[0])>min(a[1],bridge[1])+margin for a in (here,other)):continue
            intervals.extend((bridge,other))
            seen.add(neighbor);queue.append(neighbor)
    reach=0.
    for lo,hi in sorted(intervals):
        if lo>reach+margin:break
        reach=max(reach,hi)
    return max(0.,local,reach)


def limits(session,steps,index,profile,layout,graph=None,prior_layouts=None):
    profile=effective_profile(profile,layout)
    state=timeline_state(session,steps,index,layout,graph,prior_layouts)
    op=steps[index]
    bend=state.bends[op.bend_id]
    zone=bend.bend_zone
    results=[]
    if profile.geometry_estimated:
        results.append(Finding("REFERENCE_GEOMETRY"))
    # A full native extrusion fills the cutout inside an interrupted bend
    # zone. Keep sampling and retain true collision findings, but an
    # otherwise successful cycle cannot become SAMPLED_CLEAR. Use a distinct
    # warning so an actual GEOMETRY_UNVERIFIED kernel failure still blocks Auto.
    for bid in getattr(getattr(session, "panel_build", None), "unrepresented_bend_zones", ()):
        results.append(Finding("INTERRUPTED_BEND_GEOMETRY", component=bid))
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
    if layout.virtual:
        results.append(Finding("VIRTUAL_TOOLING"))
    if zone.thickness_mm>profile.max_thickness_mm+1e-6:
        results.append(Finding("THICKNESS_LIMIT"))
    grip=_flat_reach(session,state,bend,bend.fixed_panel,-1)
    flange=_flat_reach(session,state,bend,bend.moving_panel,1)
    if getattr(getattr(layout,"tool",None),"section",None)=="reference_rounded":
        # The bottom land of the 44-degree reference profile is 15 mm.
        # Its cylindrical fillet removes r*cot(44/2) of straight bearing
        # surface from the nominal corner. Do not count this curved area
        # as planar clamp contact.
        from math import radians,tan
        grip=max(0.,min(grip,15.)-layout.tool.nose_radius_mm/tan(radians(22.)))
    if grip<profile.min_grip_mm-1e-6:
        results.append(Finding("GRIP_LIMIT",available_mm=grip,required_mm=profile.min_grip_mm))
    if flange<profile.min_flange_mm-1e-6:
        results.append(Finding("FLANGE_LIMIT",available_mm=flange,required_mm=profile.min_flange_mm))
    if enabled():emit("LIMIT_DIMENSIONS",grip_mm=grip,required_grip_mm=profile.min_grip_mm,
                      flange_mm=flange,required_flange_mm=profile.min_flange_mm,
                      opposite=layout.opposite,**operation_data(steps,index))
    return tuple(results)


def _potential(a,b):
    # Positive-volume overlap can't occur for separated AABBs. Exact kernel
    # is still used for overlapping or touching boxes.
    gap=compute_aabb_gap(a.BoundBox,b.BoundBox)
    return gap is None or gap<=1e-7


def _bbox_tuple(box):
    return tuple(box[k] for k in ("xmin","ymin","zmin","xmax","ymax","zmax")) if box else None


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
    # OCC may report a tiny positive boundary distance (e.g. 1.8e-15 mm)
    # for intersecting solids. The folding oracle must evaluate Common
    # first for overlapping boxes, including release and frame contacts.
    # This is local to folding, without changing the CNC clearance engine.
    r=check_pair_clearance(a,b,near_tolerance_mm=1e-7,volume_tolerance_mm3=1e-4,
                           prefer_overlap_first=True,
                           _shared_shape_a_check=shared(a,"shape_a"),
                           _shared_shape_b_check=shared(b,"shape_b"))
    if r.status==CollisionClass.PENETRATION:
        return Finding("COLLISION",pose.phase,pose.angle_deg,names,r.overlap_volume_mm3,pose,
                       overlap_bbox_mm=_bbox_tuple(r.overlap_bbox_xyz_mm))
    if r.status in (CollisionClass.INVALID_GEOMETRY,CollisionClass.MISSING_EVIDENCE):
        return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,names,pose=pose)
    if frame_contact and r.status==CollisionClass.TOUCHING:
        return Finding("FRAME_CONTACT",pose.phase,pose.angle_deg,names,pose=pose)
    if r.status not in (CollisionClass.CLEAR,CollisionClass.NEAR_CONTACT,CollisionClass.TOUCHING):
        return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,names,pose=pose)
    return None


class _PairCache:
    """All proof and bounds state is owned by ONE folding screen.

    No native shapes or verdicts survive a change of source/tool/layout.
    The LRU bounds/tree cache and clear-pair cache are explicitly bounded.
    """
    def __init__(self):
        self.validated_zone=None
        self.items=OrderedDict()
        self.cleared=OrderedDict()
        self.counts=dict(aabb=0,slab=0,bvh=0,reused=0,exact=0,frame=0)

    def metadata(self,key,shape,hint=None):
        row=self.items.get(key)
        if row is None:
            box=bounds(shape.BoundBox)
            row=[box,None,False,None,hint or oriented(box)]
            self.items[key]=row
        self.items.move_to_end(key)
        while len(self.items)>128:self.items.popitem(last=False)
        return row

    def remember(self,key):
        self.cleared[key]=None
        self.cleared.move_to_end(key)
        while len(self.cleared)>8192:self.cleared.popitem(last=False)

    def pair(self,a,b,ka,kb,name,pose,frame_contact,hinta=None,hintb=None,source_validity=None):
        ra,rb=self.metadata(ka,a,hinta),self.metadata(kb,b,hintb)
        ba,bb=ra[0],rb[0]
        if ba is not None and bb is not None and separated(ba,bb,1e-7):
            self.counts["aabb"]+=1
            return None
        for row,shape,key in ((ra,a,ka),(rb,b,kb)):
            if row[3] is None:
                # The builder validated this exact object in machine space.
                # Other shapes retain exact validity checking unless the private
                # builder supplies a strictly proven immutable rigid source.
                row[3]=((True,"valid") if shape is not None and shape is self.validated_zone
                        else ((source_validity(key[1],shape) if source_validity is not None else None)
                              or check_solid_validity(shape)))
            if not row[3][0]:
                return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,name,pose=pose)
        if slab_proof(ra[4],rb[4],frame_contact=frame_contact):
            self.counts["slab"]+=1
            return None
        # Exact boundary-box hierarchy, with containment and a numerical
        # margin. Do not use approximate mesh negatives as geometric proof.
        if (ba is not None and bb is not None and
                not contains(ba,bb,1e-4) and not contains(bb,ba,1e-4)):
            for row,shape in ((ra,a),(rb,b)):
                if not row[2]:
                    row[1]=face_tree(shape);row[2]=True
            if proven_separate(ba,bb,ra[1],rb[1],1e-4):
                self.counts["bvh"]+=1
                return None
        # For frame contact, exact boundary distance is itself evidence.
        # All other folding pairs only classify positive overlap volume;
        # exact Common is sufficient, including containment and touching.
        if frame_contact or ba is None or bb is None:
            self.counts["frame"]+=1
            return _pair(a,b,name,pose,frame_contact=frame_contact)
        self.counts["exact"]+=1
        try:
            volume,box=_evaluate_common_volume(a,b,include_bbox=True)
        except Exception:
            return Finding("GEOMETRY_UNVERIFIED",pose.phase,pose.angle_deg,name,pose=pose)
        if volume>1e-4:
            return Finding("COLLISION",pose.phase,pose.angle_deg,name,volume,pose,
                           overlap_bbox_mm=_bbox_tuple(box))
        return None


def _rigid_groups(g):
    # Every component other than the active bend zone belongs to one of two
    # rigid subtrees. Their internal relative positions do not change during
    # this step, even when the entire moving subtree rotates.
    moving={g.state.bends[g.bid].moving_panel}
    for bend in g.state.ordered_bends:
        if bend.fixed_panel in moving:moving.add(bend.moving_panel)
    groups={name:(1 if name in moving else 0) for name in g.state.transforms}
    groups.update(("bend_zone:"+b.bend_id,groups[b.fixed_panel])
                  for b in g.state.ordered_bends if b.bend_id!=g.bid)
    return groups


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


class ScreenCheckpoint:
    """A bounded, in-memory continuation for one immutable check request."""
    def __init__(self):
        self.iterator=None
        self.identity=None
        self.report=Report("TIME_LIMIT")
        self.total=0
        self.trace=None

    def close(self):
        if self.iterator is not None:self.iterator.close()
        self.iterator=None


@trace_validation("SCREEN")
def screen(session,steps,index,profile,layout,*,seconds=20.,deadline=None,
           cancelled=lambda:False,progress=lambda n,total:None,graph=None,step_deg=5.,prior_layouts=None,
           rejection_proofs=None,reuse_static=True,diagnose_geometry=False,checkpoint=None,work=None,mode="quick",trace=None):
    if not isfinite(step_deg) or not 1<=step_deg<=10:
        raise ValueError("Invalid folding sample step")
    if deadline is None:deadline=monotonic()+max(.01,seconds)
    owned=checkpoint is None
    job=ScreenCheckpoint() if owned else checkpoint
    # Resuming is legal only for the identical source, program and layout.
    identity=(id(session),tuple(steps),index,profile,layout,graph,step_deg,
              dict(prior_layouts or {}),id(rejection_proofs),reuse_static,diagnose_geometry,mode,id(trace))
    if job.identity is not None and job.identity!=identity:
        raise ValueError("Cannot resume a different folding check")
    if job.iterator is None:
        if job.identity is not None:raise ValueError("Folding check has closed")
        job.identity=identity
        job.trace=trace if trace is not None or mode=="quick" else []
        job.iterator=_screen_steps(session,steps,index,profile,layout,graph=graph,
                  step_deg=step_deg,prior_layouts=prior_layouts,rejection_proofs=rejection_proofs,
                  reuse_static=reuse_static,diagnose_geometry=diagnose_geometry,work=work,mode=mode,trace=job.trace)
    def snapshot(report):
        # A suspended check can be inside an OCC pair. Only expose the
        # prefix accounted for by the report, including a confirmed hit.
        if job.trace and not report.poses and report.samples:
            return replace(report,poses=tuple(job.trace[:report.samples]))
        return report
    try:
        while True:
            if cancelled():
                job.close()
                return snapshot(replace(job.report,status="CANCELLED"))
            if monotonic()>=deadline:
                return snapshot(job.report)
            try:
                sample=next(job.iterator)
            except StopIteration as finished:
                job.close()
                result=finished.value
                # An exact collision is evidence even if one native call
                # overran its soft time slice; never turn a late clear into
                # a claimed completed check beyond the global deadline.
                return snapshot(result)
            if sample is not None:
                n,total,constraints=sample
                job.report=Report("TIME_LIMIT",constraints,n)
                job.total=total
                if n:progress(n,total)
    except JobCancelled:
        job.close()
        return snapshot(replace(job.report,status="CANCELLED"))
    finally:
        if owned:job.close()


def _screen_steps(session,steps,index,profile,layout,*,graph=None,step_deg=5.,
                  prior_layouts=None,rejection_proofs=None,reuse_static=True,diagnose_geometry=False,work=None,mode="quick",trace=None):
    graph=graph or folding_graph(session.graph)
    try:
        validate_layout(profile,layout,bend_length(session,steps[index].bend_id))
        constraints=limits(session,steps,index,profile,layout,graph,prior_layouts)
    except (ValueError,TypeError,KeyError) as exc:
        if enabled():emit("SCREEN_INVALID_LAYOUT",error=str(exc),**operation_data(steps,index))
        return Report("BLOCKED",(Finding("LAYOUT_INVALID"),))
    blockers = tuple(f for f in constraints if f.code not in _WARNINGS)
    # Diagnostic-only Mesh may examine a physically blocked part's displayed
    # geometry. Keep production/Auto strict and retain all capacity blockers.
    if blockers and (not diagnose_geometry or any(f.code not in ("GRIP_LIMIT", "FLANGE_LIMIT") for f in blockers)):
        return Report("BLOCKED",constraints)
    n=0
    yield n,0,constraints
    cache=_PairCache() if reuse_static else None
    try:
        g=Geometry(session,steps,index,profile,layout,graph,prior_layouts)
        poses=cycle(g.start,g.target,profile.clamp_opening_mm,step_deg)
        groups=_rigid_groups(g) if cache is not None else {}
        from ..core.kinematics2d.trajectory_sampling import Sampling
        from .kinematics import refined_positions
        sampling=Sampling(mode)
        if mode in ("extended","diagnostic"):
            from ..commands.path_review import Result, closest
            trajectory=Result(mode,reference=not reuse_static)
        else:
            trajectory=None
        for position,pose in refined_positions(poses,sampling):
            yield None
            sheet,machine=g.collision_at(pose) if cache is not None else g.at(pose)
            if trace is not None:
                trace.append(pose)
            if mode!="quick":
                active=g.state.bends[g.bid]
                sampling.observe({k:bounds(v.BoundBox) for k,v in sheet},
                                 {k:bounds(v.BoundBox) for k,v in machine},
                                 (active.fixed_panel,active.moving_panel,"bend_zone:"+g.bid),
                                 (active.fixed_panel,"bend_zone:"+g.bid))
            # Keep the actual count for reports and checkpoint resumption.
            # Estimate the total from path progress, not the coarse pose count.
            total=(n+1)*len(poses)/position
            if enabled():emit("SCREEN_SAMPLE",sample=n+1,total=round(total),pose=pose_data(pose),**operation_data(steps,index))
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
            if cache is not None:
                cache.validated_zone=getattr(g,"validated_zone",None)
            validity={}
            hints={}
            def hint(name):
                if name not in hints:hints[name]=g.collision_box(name,pose)
                return hints[name]
            def pair(name,a,other,b,*,frame_contact=False):
                if cache is None:
                    return _pair(a,b,name+" / "+other,pose,frame_contact=frame_contact,validity=validity)
                ka,kb=signature[id(a)],signature[id(b)]
                # Internal geometry of a rigid subtree is exactly invariant.
                # Active deforming zone and all cross-machine pairs retain
                # their full absolute transform and angle identity.
                key=("rigid",name,other) if name in groups and other in groups and groups[name]==groups[other] else (ka,kb,frame_contact)
                if key in cache.cleared:
                    cache.counts["reused"]+=1
                    return None
                finding=cache.pair(a,b,ka,kb,name+" / "+other,pose,frame_contact,hint(name),hint(other),g.collision_validity)
                if finding is None:cache.remember(key)
                return finding
            # A user-imported or generated tool must fit the actual clamp
            # beam on EVERY folding machine. For a generic profile the beam
            # envelope follows the declared tool dimensions, but an imported
            # solid may have a completely different top mounting surface.
            # Do not let a detached tool become an eligible Auto candidate.
            if n==0 and layout.tool is not None:
                beam=dict(machine)["clamp_beam"]
                for name,shape in machine:
                    if not name.startswith("finger:"):continue
                    yield None
                    f=pair(name,shape,"clamp_beam",beam)
                    if f:
                        return Report("COLLISION" if f.code=="COLLISION" else "UNVERIFIED",
                                      constraints+(f,),n+1)
                    if shape.distToShape(beam)[0]>.05:
                        return Report("BLOCKED",constraints+(Finding("MOUNTING_LIMIT",
                                      pose.phase,pose.angle_deg,name+" / clamp_beam",pose=pose),),n+1)
            # Check every sheet component against the machine, including
            # already formed flanges on both sides. No end-zone exceptions.
            if work is not None and cache is not None and len(sheet)*(len(sheet)-1+2*len(machine)) >= 512:
                pairs = work.pairs(sheet, machine)
            else:
                pairs = ((name, shape, other, solid) for i,(name,shape) in enumerate(sheet)
                         for other,solid in (*sheet[i+1:],*machine))
            for name,shape,other,solid in pairs:
                yield None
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
                yield None
                f=pair("folding_leaf",leaf,name,shape)
                if f:
                    status="COLLISION" if f.code=="COLLISION" else "BLOCKED" if blockers else "UNVERIFIED"
                    return Report(status,constraints+(f,),n+1)
            if trajectory is not None:
                trajectory.samples+=1
                # Check clearances to the surrounding machine. Normal
                # sheet supports are covered by the folding oracle above.
                extra=tuple((name,shape) for name,shape in machine if name.startswith("frame") or name=="clamp_beam")
                if extra:
                    from .kinematics import phase_fraction
                    fraction=phase_fraction(pose,g.start,g.target,profile.clamp_opening_mm)
                    yield from closest(trajectory,pose.phase,fraction,pose.angle_deg,
                                       sheet,extra,1e-4)
            n+=1
            yield n,total,constraints
    except (RuntimeError,ValueError,TypeError,AttributeError,ImportError) as exc:
        if enabled():
            from traceback import format_exc
            emit("SCREEN_GEOMETRY_ERROR",error=str(exc),traceback=format_exc(),samples=n,**operation_data(steps,index))
        return Report("BLOCKED" if blockers else "UNVERIFIED",constraints+(Finding("GEOMETRY_UNVERIFIED"),),n)
    finally:
        if cache is not None and enabled():
            emit("SCREEN_PERFORMANCE",**cache.counts,samples=n,**operation_data(steps,index))
    return Report("BLOCKED" if blockers else "UNVERIFIED" if constraints else "SAMPLED_CLEAR",constraints,n,
                  poses=tuple(trace or ()),trajectory=trajectory)


_FAMILY_LIMITS=("GRIP_LIMIT","FLANGE_LIMIT","ANGLE_LIMIT","RADIUS_LIMIT",
                "THICKNESS_LIMIT","PREBEND_SIDE")


def _family_blocked(report):
    """Only proven layout-independent preflight blockers prune a family."""
    codes={f.code for f in report.findings}
    return (report.status=="BLOCKED" and not report.samples and
            bool(codes.intersection(_FAMILY_LIMITS)) and
            codes <= set(_FAMILY_LIMITS+_WARNINGS))


@dataclass(frozen=True)
class TrialSummary:
    tool_name: str | None
    opposite: bool
    lengths_mm: tuple
    status: str
    findings: tuple
    samples: int
    finished: bool


class _TrialEvidence:
    """One concrete example per tool/side; no extra solver work or CAD objects."""

    def __init__(self):
        self.rows = {}

    def add(self, key, tool, opposite):
        self.rows[key] = TrialSummary(tool.name if tool is not None else None,
                                     opposite, (), "UNCHECKED", (), 0, False)

    def record(self, key, layout, report):
        old = self.rows[key]
        # Prefer an actual sampled collision or concrete completed rejection
        # over a partial timeout; retain the central/early candidate otherwise.
        rank = {"UNCHECKED": 0, "TIME_LIMIT": 1, "CANCELLED": 1,
                "BLOCKED": 2, "UNVERIFIED": 3, "COLLISION": 4, "SAMPLED_CLEAR": 5}
        if (rank.get(report.status, 0), report.samples if report.status == "TIME_LIMIT" else 0) > (
                rank.get(old.status, 0), old.samples if old.status == "TIME_LIMIT" else 0):
            self.rows[key] = replace(old, lengths_mm=layout.lengths_mm,
                                    status=report.status, findings=report.findings,
                                    samples=report.samples)

    def finish(self, key):
        row = self.rows[key]
        if row.status == "UNCHECKED":
            row = replace(row, status="BLOCKED", findings=(Finding("NO_FINGERS"),))
        self.rows[key] = replace(row, finished=row.status not in ("TIME_LIMIT", "CANCELLED"))

    def error(self, key):
        row = self.rows[key]
        if row.status == "UNCHECKED":
            self.rows[key] = replace(row, status="TIME_LIMIT", findings=(Finding("SEARCH_LIMIT"),))

    def result(self, report):
        return None, replace(report, trials=tuple(self.rows.values()))


@trace_validation("AUTO")
def auto_layout(session,steps,index,profile,*,virtual=False,seconds=30.,cancelled=lambda:False,
                progress=lambda n,total:None,step_deg=5.,prior_layouts=None,tools=(),weights=None,work=None):
    if tools or weights is not None:
        return _library_auto(session,steps,index,profile,tuple(tools),virtual=virtual,seconds=seconds,
                             cancelled=cancelled,progress=progress,step_deg=step_deg,prior_layouts=prior_layouts,weights=weights,work=work)
    deadline=monotonic()+seconds
    graph=folding_graph(session.graph)
    length=bend_length(session,steps[index].bend_id)
    last=Report("BLOCKED",(Finding("NO_FINGERS"),))
    representative=None
    evidence=_TrialEvidence()
    for opposite in (False,True):evidence.add(opposite,None,opposite)
    try:
        for opposite in (False,True):
            proofs=[]  # orientation and preceding steps fixed within this loop
            for layout in candidates(profile,length,opposite,virtual=virtual):
                if cancelled():return evidence.result(Report("CANCELLED"))
                if monotonic()>=deadline:return evidence.result(Report("TIME_LIMIT"))
                proof=next((x for x in proofs if x.applies(layout)),None)
                report=proof.report if proof is not None else screen(
                    session,steps,index,profile,layout,deadline=deadline,
                    cancelled=cancelled,progress=progress,graph=graph,step_deg=step_deg,
                    prior_layouts=prior_layouts,rejection_proofs=proofs,work=work)
                if enabled():emit("AUTO_CANDIDATE",layout=layout_data(layout),reused_proof=proof is not None,
                                  report=report_data(report),**operation_data(steps,index))
                evidence.record(opposite,layout,report)
                if report.status=="SAMPLED_CLEAR":
                    return layout,report
                if report.status=="UNVERIFIED" and report.samples and all(
                        f.code in _WARNINGS for f in report.findings):
                    # Geometry tested to completion, with non-blocking warnings.
                    return layout,report
                if report.status in ("TIME_LIMIT","CANCELLED"):
                    return evidence.result(report)
                if representative is None and report.status in ("COLLISION","UNVERIFIED"):
                    representative=report
                last=report
                if _family_blocked(report):break
            evidence.finish(opposite)
    except ValueError as exc:
        if enabled():emit("AUTO_SEARCH_ERROR",error=str(exc),**operation_data(steps,index))
        return evidence.result(Report("TIME_LIMIT",(Finding("SEARCH_LIMIT"),)))
    # A finite set of station offsets cannot prove that every possible
    # setup is impossible. Retain the last concrete collision as evidence.
    if representative is not None:
        # Prefer the first (central, shortest-inventory) concrete rejection to
        # an incidental boundary contact at the final extreme trial offset.
        return evidence.result(Report("UNVERIFIED",representative.findings+(Finding("SEARCH_LIMIT"),),representative.samples))
    return evidence.result(last)

def _library_auto(session,steps,index,profile,tools,*,virtual,seconds,cancelled,
                  progress,step_deg,prior_layouts,weights=None,work=None):
    """Round-robin independent tool/orientation families under one time limit.

    A tool without feasible stock never masks another tool. No rejection
    proof crosses tool or loading-side identities. A timed-out candidate is
    unresolved, never clear; exact native calls may overrun a soft deadline.
    """
    deadline=monotonic()+seconds
    graph=folding_graph(session.graph)
    length=bend_length(session,steps[index].bend_id)
    families=[]
    evidence=_TrialEvidence()
    # A nonempty user library is actual selected inventory; never substitute
    # the machine-profile example stock for it. Stable ordering is independent
    # of the active bend assignment. Try each tool in the normal orientation
    # before trying opposite loadings.
    ordered=tuple(sorted(tools,key=lambda t:(t.name.casefold(),t.id))) or (None,)
    previous=(prior_layouts or {}).get(steps[index-1].operation_id) if index and weights else None
    generate_rows = work.candidates if work is not None else candidates
    for opposite in (False,True):
        for tool in ordered:
            rows=iter(generate_rows(profile,length,opposite,tool=tool,virtual=virtual,
                                 previous=previous,weights=weights))
            families.append((rows,[]))
            evidence.add(id(rows),tool,opposite)
    fallback=None
    representative=None
    last=Report("BLOCKED",(Finding("NO_FINGERS"),))
    incomplete=False
    timed_out=None
    active={}
    max_live=8
    try:
        while families:
            if cancelled():return evidence.result(Report("CANCELLED"))
            if monotonic()>=deadline:
                incomplete=True;break
            remaining=[]
            proposals=[]
            for rows,proofs in families:
                if cancelled():return evidence.result(Report("CANCELLED"))
                if monotonic()>=deadline:
                    incomplete=True;break
                key=id(rows)
                saved=active.get(key)
                if saved is not None:
                    proposals.append((saved[0],rows,proofs));continue
                try:
                    layout=next(rows)
                except JobCancelled:
                    return evidence.result(Report("CANCELLED"))
                except StopIteration:
                    evidence.finish(key)
                    continue
                except ValueError as exc:
                    evidence.error(key)
                    incomplete=True
                    if enabled():emit("AUTO_SEARCH_ERROR",error=str(exc),**operation_data(steps,index))
                    continue
                proposals.append((layout,rows,proofs))
            if weights:
                from .priorities import cost
                proposals.sort(key=lambda row:cost(row[0],previous,weights))
            for ordinal,(layout,rows,proofs) in enumerate(proposals):
                if cancelled():return evidence.result(Report("CANCELLED"))
                now=monotonic()
                if now>=deadline:
                    incomplete=True;break
                count=len(remaining)+len(proposals)-ordinal
                candidate_end=min(deadline,now+max(.25,(deadline-now)/max(1,count)))
                key=id(rows)
                saved=active.get(key)
                proof=next((x for x in proofs if x.applies(layout)),None)
                if proof is not None:
                    if saved is not None:
                        if saved[1] is not None:saved[1].close()
                        active.pop(key,None)
                    report=proof.report
                else:
                    # Do not silently discard a candidate because it needed
                    # another time slice. Bound live native geometry to eight
                    # jobs; defer other proposals without advancing their stock
                    # or station iterator.
                    if saved is None:
                        if sum(job is not None for _,job in active.values())>=max_live:
                            active[key]=(layout,None)
                            remaining.append((rows,proofs));continue
                        job=ScreenCheckpoint();active[key]=(layout,job)
                    else:
                        job=saved[1]
                        if job is None:
                            if sum(j is not None for _,j in active.values())>=max_live:
                                remaining.append((rows,proofs));continue
                            job=ScreenCheckpoint();active[key]=(layout,job)
                    report=screen(session,steps,index,profile,layout,deadline=candidate_end,
                        cancelled=cancelled,progress=progress,graph=graph,step_deg=step_deg,
                        prior_layouts=prior_layouts,rejection_proofs=proofs,checkpoint=job,work=work)
                    if report.status!="TIME_LIMIT" or job.iterator is None:
                        job.close();active.pop(key,None)
                if enabled():emit("AUTO_CANDIDATE",layout=layout_data(layout),reused_proof=proof is not None,
                                  report=report_data(report),**operation_data(steps,index))
                evidence.record(key,layout,report)
                if report.status=="SAMPLED_CLEAR":return layout,report
                if report.status=="CANCELLED":return evidence.result(report)
                if report.status=="UNVERIFIED" and report.samples and all(
                        f.code in _WARNINGS for f in report.findings):
                    if fallback is None:fallback=(layout,report)
                    if virtual or profile.geometry_estimated or (tools and all(t.geometry_estimated for t in tools)):
                        return layout,report
                    continue
                if report.status=="TIME_LIMIT":
                    if key not in active:incomplete=True
                    if timed_out is None or report.samples>timed_out.samples:timed_out=report
                if representative is None and report.status in ("COLLISION","UNVERIFIED"):representative=report
                last=report
                if _family_blocked(report):
                    evidence.finish(key)
                    if enabled():emit("AUTO_FAMILY_BLOCKED",layout=layout_data(layout),
                                      report=report_data(report),**operation_data(steps,index))
                    continue
                remaining.append((rows,proofs))
            else:
                families=remaining
                continue
            break
    finally:
        for _,job in active.values():
            if job is not None:job.close()
    if fallback is not None:return fallback
    if incomplete:
        timed_out=timed_out or Report("TIME_LIMIT")
        return evidence.result(Report("TIME_LIMIT",timed_out.findings+(Finding("SEARCH_LIMIT"),),timed_out.samples))
    if representative is not None:
        return evidence.result(Report("UNVERIFIED",representative.findings+(Finding("SEARCH_LIMIT"),),representative.samples))
    return evidence.result(last)
