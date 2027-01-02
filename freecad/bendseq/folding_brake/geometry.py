"""One native OCC geometry source for both preview and collision checks.
Machine geometry is parametric and approximate until measured by the user.
No document creation, external downloads or changes to the press-brake scene.
"""
from ..core.kinematics2d.native_bend_solid_3d import (
    build_multi_bend_sheet_components, _apply_rigid_transform, _passive_zone, _zone_in_frame, zone_outline,
)
from ..core.kinematics2d.panel_kinematics import hinge_transform, RigidTransform

from .kinematics import placement, Pose
from ..core.kinematics2d.native_collision_3d import check_solid_validity
from math import isfinite


def _proper_motion(tf):
    """Strict finite, orientation-preserving rigid motion; fail closed."""
    try:
        r,t=tf.rotation,tf.translation
        if not all(isfinite(x) and abs(x)<=1e7 for x in t):return False
        if not all(isfinite(x) for row in r for x in row):return False
        if any(abs(sum(r[i][k]*r[j][k] for k in range(3))-(i==j))>1e-12
               for i in range(3) for j in range(3)):return False
        det=sum(r[0][i]*(r[1][(i+1)%3]*r[2][(i+2)%3]-r[1][(i+2)%3]*r[2][(i+1)%3]) for i in range(3))
        return abs(det-1.)<=1e-12
    except Exception:return False
from .collision_bounds import bounds,oriented


def effective_profile(profile, layout):
    """Resolve the selected operation snapshot without mutating the machine.

    Missing custom tooling keeps the original measured/reference profile.
    Replacing a reference tool cannot turn estimated machine geometry into
    measured geometry.
    """
    tool=getattr(layout,"tool",None)
    if tool is None:return profile
    from dataclasses import replace
    result=tool.profile(profile)
    if profile.geometry_estimated and not result.geometry_estimated:
        result=replace(result,geometry_estimated=True)
    return result


def _prism(x0,x1,outline):
    import FreeCAD as App
    import Part
    pts=[App.Vector(x0,y,z) for y,z in outline]
    result=Part.Face(Part.makePolygon(pts+[pts[0]])).extrude(App.Vector(x1-x0,0,0))
    if result.isNull() or not result.isValid() or not result.isClosed() or result.Volume<=0:
        raise ValueError("Invalid folding machine geometry")
    return result


def _box(x0,x1,y0,y1,z0,z1):
    return _prism(x0,x1,((y0,z0),(y1,z0),(y1,z1),(y0,z1)))


def machine_shapes(profile,layout,thickness,pose):
    import FreeCAD as App
    p=effective_profile(profile,layout)
    xl,xr=-p.width_mm/2,p.width_mm/2
    z=thickness+pose.clamp_lift_mm
    if p.visual_model=="native_reference":
        from .models.reference import machine_shapes as native_shapes
        return native_shapes(p,layout,thickness,pose)
    if p.visual_model!="generic":
        raise ValueError("Legacy folding model must be migrated")
    bed=_box(xl,xr,-p.bed_depth_mm,0.,-p.bed_height_mm,0.)
    shapes=[("bed",bed)]
    tool=getattr(layout,"tool",None)
    for i,(lo,hi) in enumerate(layout.spans):
        if tool is not None:
            from .tool_library import tool_shape
            shape=tool_shape(tool,lo,hi,z)
        else:
            shape=_prism(lo,hi,((-p.finger_depth_mm,z),(0.,z),
                (-p.finger_top_setback_mm,z+p.finger_height_mm),
                (-p.finger_depth_mm,z+p.finger_height_mm)))
        shapes.append((f"finger:{i+1}",shape))
    z+=p.finger_height_mm
    front=-p.finger_top_setback_mm
    rear=front-p.beam_depth_mm
    beam=_box(xl,xr,rear,front,z,z+p.beam_height_mm)
    shapes.append(("clamp_beam",beam))
    moving=_box(xl,xr,p.leaf_gap_mm,p.leaf_gap_mm+p.leaf_depth_mm,-p.leaf_height_mm,0.)
    hinge=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                          (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
    shapes.append(("folding_leaf",_apply_rigid_transform(moving,hinge,App)))
    # Conservative simple side-housing envelopes. Their dimensions are
    # profile data, not inferred from a photo or unrelated press frame.
    for name,l,r in (("frame_left",xl-p.frame_width_mm,xl),("frame_right",xr,xr+p.frame_width_mm)):
        shapes.append((name,_box(l,r,-p.bed_depth_mm,p.leaf_gap_mm+p.leaf_depth_mm,
                                 -p.bed_height_mm,p.frame_height_mm)))
    return tuple(shapes)


class Geometry:
    def __init__(self,session,steps,index,profile,layout,graph=None,prior_layouts=None):
        from .kinematics import timeline_state
        self.session=session
        self.profile=effective_profile(profile,layout)
        self.layout=layout
        self.bid=steps[index].bend_id
        self.state=timeline_state(session,steps,index,layout,graph,prior_layouts)
        self.start=self.state.angles[self.bid]
        self.target=steps[index].target_angle_deg
        zone=self.state.bends[self.bid].bend_zone
        self.thickness=zone.thickness_mm
        self.pose_transform=placement(self.state,self.bid,layout.part_x_mm)
        from ..core.kinematics2d.source_geometry import source_geometry
        self.sources = source_geometry(session, self.thickness)
        self.panel_cache = self.sources.prisms
        self.zone_cache={}
        self.visual_mesh_cache=None
        self.machine_cache=None
        # Private, one-operation collision snapshots; never returned to the
        # interactive viewer or retained across different operations/tools.
        self._collision_sheet=None
        self._collision_parts={}
        self.validated_zone=None
        self._collision_machine={}
        self._neutral_bounds={}
        self._collision_sources={}
        self._source_checks={}

    def _sheet_at(self,pose):
        import FreeCAD as App
        self.state.set_angle(self.bid,pose.angle_deg)
        components=build_multi_bend_sheet_components(
            self.state,self.session.panel_build,segments=32,
            panel_prism_cache=self.panel_cache,zone_shape_cache=self.zone_cache)
        return tuple((name,_apply_rigid_transform(shape,self.pose_transform,App))
                     for name,shape in components.named_shapes())

    def _machine_at(self,pose,*,collision=False):
        import FreeCAD as App
        # Cache the neutral exact BReps; apply only the two actual rigid
        # movements. Never change collision tessellation or tolerances.
        if self.machine_cache is None:
            self.machine_cache = self.sources.neutral_machine(
                (self.profile, self.layout, self.thickness),
                lambda: machine_shapes(self.profile, self.layout, self.thickness, Pose("CLAMP",0.,0.,0.)))
        p=self.profile
        lift=RigidTransform(translation=(0.,0.,pose.clamp_lift_mm))
        hinge=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                              (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
        def transformed(name,shape):
            if name.startswith("finger:") or name=="clamp_beam":
                value,tf=pose.clamp_lift_mm,lift
            elif name=="folding_leaf":
                value,tf=pose.leaf_angle_deg,hinge
            else:
                value,tf=0.,None
            if collision:
                previous=self._collision_machine.get(name)
                if previous is not None and previous[0]==value:return previous[1]
            result=_apply_rigid_transform(shape,tf,App) if value else shape
            if collision:
                self._collision_machine[name]=(value,result)
                self._collision_sources[name]=(result,shape,(tf,) if value else ())
            return result
        return tuple((name,transformed(name,shape)) for name,shape in self.machine_cache)

    def at(self,pose):
        return self._sheet_at(pose),self._machine_at(pose)

    def _collision_sheet_at(self,pose):
        import FreeCAD as App
        # First use the existing complete native builder to validate the
        # source faces/prisms, count and topology. Subsequent poses reuse
        # exact unchanged component shapes and invoke the SAME builders
        # for changed transforms/angles. No second approximation is used.
        initial=self._collision_sheet is None
        if initial:
            built=dict(self._sheet_at(pose))
        else:
            self.state.set_angle(self.bid,pose.angle_deg)
            built={}
        current={}
        for panel in self.session.panel_build.panels:
            name=panel.panel_id
            tf=self.state.transforms[name]
            previous=self._collision_parts.get(name)
            if previous is not None and previous[0]==tf:shape=previous[1]
            elif initial:shape=built[name]
            else:
                solid=_apply_rigid_transform(self.panel_cache[name],tf,App)
                shape=_apply_rigid_transform(solid,self.pose_transform,App)
            current[name]=(tf,shape)
            self._collision_sources[name]=(shape,self.panel_cache[name],(tf,self.pose_transform))
        for bend in self.state.ordered_bends:
            name="bend_zone:"+bend.bend_id
            stamp=(self.state.angles[bend.bend_id],self.state.transforms[bend.fixed_panel])
            previous=self._collision_parts.get(name)
            if previous is not None and previous[0]==stamp:shape=previous[1]
            elif initial:
                shape=built[name]
                self._collision_sources.pop(name,None)
            elif bend.bend_id!=self.bid:
                shape=_passive_zone(self.state,bend,32,self.zone_cache,App,self.pose_transform).shape
                # _passive_zone obtains this exact cached source copy, then
                # applies the combined native pose. The source remains private.
                key=(bend.bend_zone,bend.bend_id,bool(bend.moving_left),
                     float(stamp[0]),RigidTransform(),32)
                local=self.zone_cache.get(key)
                place=RigidTransform(self.pose_transform.rotation,self.pose_transform.translation)
                if local is not None:
                    self._collision_sources[name]=(shape,local.shape,(stamp[1].then(place),))
                else:self._collision_sources.pop(name,None)
            else:
                # Build directly in machine coordinates. The native builder
                # checks this exact solid for validity, closure and volume.
                place=RigidTransform(self.pose_transform.rotation,self.pose_transform.translation)
                tf=self.state.transforms[bend.fixed_panel].then(place)
                shape=_zone_in_frame(self.state,bend,tf,32).shape
                self.validated_zone=shape
                self._collision_sources.pop(name,None)
            current[name]=(stamp,shape)
        self._collision_parts=current
        return tuple((name,shape) for name,(_,shape) in current.items())

    def collision_at(self,pose):
        # The sheet is stationary throughout clamping, return and release.
        # Cache only the latest full-angle snapshot, avoiding a large history
        # of BReps. The caller treats these private native shapes as immutable.
        if self._collision_sheet is None or self._collision_sheet[0]!=pose.angle_deg:
            self._collision_sheet=(pose.angle_deg,self._collision_sheet_at(pose))
            while len(self.zone_cache)>max(16,2*len(self.state.bends)):
                self.zone_cache.pop(next(iter(self.zone_cache)))
        return self._collision_sheet[1],self._machine_at(pose,collision=True)

    def collision_validity(self,name,shape):
        """Reuse a checked immutable source only for its own rigid copies.

        No proof for arbitrary/missing geometry, active arcs, non-rigid
        transforms, or failing/unsupported native shapes. In all those
        cases the pair checker performs its original full validity check.
        """
        row=self._collision_sources.get(name)
        if row is None or row[0] is not shape:return None
        _,source,motions=row
        if source is shape or not all(_proper_motion(tf) for tf in motions):return None
        try:
            cached=self._source_checks.get(name)
            if cached is None or cached[0] is not source:
                cached=(source,check_solid_validity(source))
                self._source_checks[name]=cached
            if not cached[1][0]:return None
            # Keep checks of the actual placed object for closure, existence
            # and volume, even though a proper isometry preserves them.
            volume=float(shape.Volume)
            if shape.isNull() or not shape.isClosed() or not isfinite(volume) or volume<=0:return None
            return True,"valid"
        except Exception:return None

    def collision_box(self,name,pose):
        # Local native bounds are exact supersets of the whole body,
        # including holes/nonconvex profiles. Transform their complete box
        # rather than treating tessellated surfaces as solid evidence.
        if name in self.panel_cache:
            source=self.panel_cache[name]
            place=RigidTransform(self.pose_transform.rotation,self.pose_transform.translation)
            tf=self.state.transforms[name].then(place)
        elif name.startswith("bend_zone:"):
            bend=self.state.bends[name.split(":",1)[1]]
            zone=bend.bend_zone
            # The native bend-zone solid is the exact polygon from this
            # section extruded along its authoritative axis. These local
            # bounds therefore include the entire polygon/prism, not a
            # separate mesh of its curved surface.
            angle=self.state.angles[bend.bend_id]
            outline=zone_outline(zone,angle,segments=32)
            ss,zz=zip(*outline)
            from math import dist
            side=1. if bend.moving_left else -1.
            u,v=zone.axis_dir_xy
            lx,ly=zone.left_xy
            local=RigidTransform(((u,lx*side,0.),(v,ly*side,0.),(0.,0.,1.)),
                                 (*zone.origin_xy,0.))
            place=RigidTransform(self.pose_transform.rotation,self.pose_transform.translation)
            tf=local.then(self.state.transforms[bend.fixed_panel]).then(place)
            box=(0.,min(ss),min(zz),dist(*zone.axis_xy),max(ss),max(zz))
            return oriented(box,tf.rotation,tf.translation)
        else:
            source=dict(self.machine_cache or ()).get(name)
            if source is None:return None
            if name.startswith("finger:") or name=="clamp_beam":
                tf=RigidTransform(translation=(0.,0.,pose.clamp_lift_mm))
            elif name=="folding_leaf":
                p=self.profile
                tf=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                                   (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
            else:tf=RigidTransform()
        if name not in self._neutral_bounds:self._neutral_bounds[name]=bounds(source.BoundBox)
        return oriented(self._neutral_bounds[name],tf.rotation,tf.translation)

    def visual_at(self,pose):
        """Use the same sheet placement and kinematics, plus optional
        approximate appearance details. Checks always use at(), never
        unmeasured decorative geometry.
        """
        sheet,machine=self.at(pose)
        if self.profile.visual_model in ("native_reference",):
            from .models.reference import parts
            machine=tuple((part.style+":"+part.name,part.shape) for part in
                          parts(self.profile,self.layout,self.thickness,pose))
        return sheet,machine
