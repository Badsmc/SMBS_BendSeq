"""One native OCC geometry source for both preview and collision checks.
Machine geometry is parametric and approximate until measured by the user.
No document creation, external downloads or changes to the press-brake scene.
"""
from ..core.kinematics2d.native_bend_solid_3d import (
    build_multi_bend_sheet_components, _apply_rigid_transform,
)
from ..core.kinematics2d.panel_kinematics import hinge_transform, RigidTransform

from .kinematics import placement, Pose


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
    section=p.visual_model=="section_v2"
    if section:
        # Short L-section: a horizontal support at Z=0 and a downward
        # front leg, without a fictitious full-depth solid underneath.
        d,h=p.bed_depth_mm,p.bed_height_mm
        leg=min(10.,d*.4)
        top=min(8.,h*.4)
        bed=_prism(xl,xr,((-d,0.),(0.,0.),(0.,-h),
                           (-leg,-h),(-leg,-top),(-d,-top)))
    else:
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
    if section:
        # The inclined face recedes away from the workpiece; the 45-degree
        # default follows from equal horizontal and vertical beam dimensions.
        beam=_prism(xl,xr,((rear,z),(front,z),(rear,z+p.beam_height_mm)))
    else:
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
        self.panel_cache={}
        self.zone_cache={}
        self.visual_mesh_cache=None
        self.machine_cache=None

    def at(self,pose):
        import FreeCAD as App
        self.state.set_angle(self.bid,pose.angle_deg)
        components=build_multi_bend_sheet_components(
            self.state,self.session.panel_build,segments=32,
            panel_prism_cache=self.panel_cache,zone_shape_cache=self.zone_cache)
        sheet=tuple((name,_apply_rigid_transform(shape,self.pose_transform,App))
                    for name,shape in components.named_shapes())
        # Cache the neutral exact BReps; apply only the two actual rigid
        # movements. Never change collision tessellation or tolerances.
        if self.machine_cache is None:
            self.machine_cache=machine_shapes(self.profile,self.layout,self.thickness,Pose("CLAMP",0.,0.,0.))
        p=self.profile
        lift=RigidTransform(translation=(0.,0.,pose.clamp_lift_mm))
        hinge=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                              (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
        machine=tuple((name,_apply_rigid_transform(shape,lift,App)
                       if (name.startswith("finger:") or name=="clamp_beam") and pose.clamp_lift_mm
                       else _apply_rigid_transform(shape,hinge,App)
                       if name=="folding_leaf" and pose.leaf_angle_deg else shape)
                      for name,shape in self.machine_cache)
        return sheet,machine

    def visual_at(self,pose):
        """Use the same sheet placement and kinematics, plus optional
        approximate appearance details. Checks always use at(), never
        unmeasured decorative geometry.
        """
        sheet,machine=self.at(pose)
        if self.profile.visual_model in ("xws070","section_v2"):
            from .models.xws070 import parts
            machine=tuple((part.style+":"+part.name,part.shape) for part in
                          parts(self.profile,self.layout,self.thickness,pose))
        return sheet,machine
