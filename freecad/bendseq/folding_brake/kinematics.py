"""Folding-only finite-radius geometry and stationary clamping coordinates."""
from dataclasses import dataclass, replace, fields
from math import cos, sin, degrees, dist, ceil
from ..core.kinematics2d.bend_zone import BendZone
from ..core.kinematics2d.panel_graph import PanelGraph
from ..core.kinematics2d.panel_kinematics import FoldState, RigidTransform, IDENTITY, hinge_transform
from ..core.kinematics2d.workpiece_placement_3d import PlacementTransform3D


@dataclass(frozen=True)
class FoldingZone(BendZone):
    """Approximation: fixed tangent is stationary, unused allowance remains
    on the leaf side. The final arc, K-factor and allowance are unchanged.
    Unlike press-brake air bending, no symmetrical mid-angle shift is used.
    """
    leading_rest: bool = False

    def arc_start_offset(self, angle_deg):
        phi=self._check_angle(angle_deg)
        rest=max(0.,self.bend_allowance_mm-self.neutral_radius_mm*phi)
        return -self.half_width_mm+(rest if self.leading_rest else 0.)

    def section_profile(self,angle_deg,segments=16):
        phi=self._check_angle(angle_deg)
        if segments<1:
            raise ValueError("Invalid section resolution")
        rest=max(0.,self.bend_allowance_mm-self.neutral_radius_mm*phi)
        zc,_=self.section_heights()
        s0=self.arc_start_offset(angle_deg)
        trailing=0. if self.leading_rest else rest
        up=1. if self.fold_angle_deg>0 else -1.
        out={}
        for name,r in (("neutral",self.neutral_radius_mm),("inner",self.inner_radius_mm),("outer",self.outer_radius_mm)):
            points=[(s0+r*sin(phi*i/segments),zc-up*r*cos(phi*i/segments))
                    for i in range(segments+1)]
            y,z=points[-1]
            points.append((y+trailing*cos(phi),z+trailing*up*sin(phi)))
            # The core preview expects an equal-size leading straight point.
            points.insert(0,(-self.half_width_mm,points[0][1]))
            out[name]=tuple(points)
        out["neutral_length"]=rest+self.neutral_radius_mm*phi
        return out

    def moving_transform(self,angle_deg,moving_left):
        phi=self._check_angle(angle_deg)
        if phi==0.:
            return RigidTransform()
        side=1. if moving_left else -1.
        u=(self.left_xy[0]*side,self.left_xy[1]*side,0.)
        up=1. if self.fold_angle_deg>0 else -1.
        w=(u[1]*up,-u[0]*up,0.)
        zc,_=self.section_heights()
        ox,oy=self.origin_xy
        s0=self.arc_start_offset(angle_deg)
        c=(ox+u[0]*s0,oy+u[1]*s0,zc)
        length=self.neutral_radius_mm*phi
        shift=RigidTransform(IDENTITY,(-u[0]*length,-u[1]*length,0.))
        return shift.then(hinge_transform(c,tuple(a+b for a,b in zip(c,w)),degrees(phi)))


def folding_graph(graph):
    edges=[]
    for edge in graph.edges:
        if edge.bend_zone is None:
            raise ValueError("Missing sheet bend zone")
        zone=FoldingZone(**{f.name:getattr(edge.bend_zone,f.name) for f in fields(BendZone)})
        edges.append(replace(edge,bend_zone=zone))
    return PanelGraph(graph.panels,edges)


def _dot(a,b):
    return sum(x*y for x,y in zip(a,b))


def _cross(a,b):
    return a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]


def placement(state,bid,part_x):
    """X along the hinge, Y toward the lifting leaf, Z up.
    Land the lower surface at bed Z=0 at the *fixed tangent*, not the
    centerline. Negative bends physically flip the part, no reflections.
    """
    bend=state.bends[bid]
    zone=bend.bend_zone
    tf=state.transforms[bend.fixed_panel]
    side=1. if bend.moving_left else -1.
    up=1. if zone.fold_angle_deg>0 else -1.
    u=(zone.left_xy[0]*side,zone.left_xy[1]*side,0.)
    def vector(v):return tuple(_dot(row,v) for row in tf.rotation)
    y=vector(u)
    z=vector((0.,0.,up))
    x=_cross(y,z)
    a,b=zone.axis_xy
    lower=-zone.thickness_mm if up>0 else 0.
    anchor=tf.point(((a[0]+b[0])/2-u[0]*zone.half_width_mm,
                     (a[1]+b[1])/2-u[1]*zone.half_width_mm,lower))
    return PlacementTransform3D((x,y,z),(part_x-_dot(x,anchor),-_dot(y,anchor),-_dot(z,anchor)))


def bend_length(session,bid):
    return dist(*session.fold_state.bends[bid].axis_xyz)


def timeline_state(session,steps,index,layout,graph=None,prior_layouts=None):
    """Prior completed absolute targets, re-rooted at the clamped panel."""
    source=session.fold_state.bends[steps[index].bend_id]
    root=source.moving_panel if layout.opposite else source.fixed_panel
    graph=graph or folding_graph(session.graph)
    current={b.bend_id:b for b in graph.rooted(root)}
    last={}
    for op in steps[:index]:last[op.bend_id]=op
    prior_layouts=prior_layouts or {}
    leading=set()
    for bid,op in last.items():
        # A finished arc has no remaining straight allowance; a previous
        # partial bend must preserve the side it was formed from even if
        # the machine clamps a different panel for this operation.
        if abs(op.target_angle_deg)>=abs(current[bid].angle_deg)-1e-8:continue
        prior=prior_layouts.get(op.operation_id)
        original=session.fold_state.bends[bid]
        prior_left=original.moving_left if not (prior and prior.opposite) else not original.moving_left
        if prior_left!=current[bid].moving_left:leading.add(bid)
    if leading:
        graph=PanelGraph(graph.panels,tuple(replace(e,bend_zone=replace(e.bend_zone,leading_rest=e.bend_id in leading))
                                             for e in graph.edges))
    state=FoldState(graph,root)
    angles={bid:0. for bid in state.bends}
    for op in steps[:index]:
        angles[op.bend_id]=op.target_angle_deg
    state.restore_angles(angles)
    return state


@dataclass(frozen=True)
class Pose:
    phase: str
    angle_deg: float
    leaf_angle_deg: float
    clamp_lift_mm: float


def cycle(start,target,opening,step_deg=5.):
    """Clamping, leaf pickup, bend, return and unclamp. Manual insertion and
    repositioning between bends are explicitly not simulated.
    """
    if abs(start)>abs(target) or start*target<0:
        raise ValueError("Invalid folding operation")
    sign=1 if target>0 else -1
    def ramp(a,b,max_step):
        n=max(1,ceil(abs(b-a)/max_step))
        return tuple(a+(b-a)*i/n for i in range(n+1))
    poses=[Pose("CLAMP",start,0.,h) for h in ramp(opening,0.,max(2.,opening/4))]
    if start:
        poses.extend(Pose("PICKUP",start,a,0.) for a in ramp(0.,abs(start),step_deg)[1:])
    poses.extend(Pose("FOLD",sign*a,a,0.) for a in ramp(abs(start),abs(target),step_deg)[1:])
    poses.extend(Pose("RETURN",target,a,0.) for a in ramp(abs(target),0.,step_deg)[1:])
    poses.extend(Pose("RELEASE",target,0.,h) for h in ramp(0.,opening,max(2.,opening/4))[1:])
    return tuple(poses)


def phase_fraction(pose,start,target,opening):
    """Report a position on its machine axis even for a truncated trace."""
    if pose.phase in ("CLAMP","RELEASE"):
        ratio=pose.clamp_lift_mm/max(opening,1e-12)
        return 1.-ratio if pose.phase=="CLAMP" else ratio
    if pose.phase=="PICKUP":
        return pose.leaf_angle_deg/max(abs(start),1e-12)
    if pose.phase=="RETURN":
        return 1.-pose.leaf_angle_deg/max(abs(target),1e-12)
    return (pose.angle_deg-start)/(target-start) if target!=start else 1.


def refined_positions(poses, sampling):
    """Report progress along the base cycle even as new samples are added."""
    yield 1.,poses[0]
    for i,(a,b) in enumerate(zip(poses,poses[1:]),1):
        angle = b.angle_deg-a.angle_deg
        leaf = b.leaf_angle_deg-a.leaf_angle_deg
        lift = b.clamp_lift_mm-a.clamp_lift_mm
        for t in sampling.interval(max(abs(angle),abs(leaf)),lift):
            pose = b if t == 1. else Pose(b.phase,a.angle_deg+t*angle,
                                          a.leaf_angle_deg+t*leaf,a.clamp_lift_mm+t*lift)
            yield i+t,pose


def refined_cycle(poses, sampling):
    """Interpolate the controller axes, never the formed panel geometry."""
    for _,pose in refined_positions(poses,sampling):
        yield pose
