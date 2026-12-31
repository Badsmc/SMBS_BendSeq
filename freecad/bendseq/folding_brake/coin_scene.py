"""Folding machine meshes on the existing Coin3D scene, not a second viewer.

The neutral machine mesh is grouped by rigid assembly and material. A frame
only updates three matrices. The sheet uses the existing batched preview
mesh builder; exact OCC screening remains independent from visual LOD.
"""
from collections import defaultdict

from ..core.kinematics2d.panel_kinematics import RigidTransform, hinge_transform
from ..core.kinematics2d.workpiece_placement_3d import PlacementTransform3D
from ..ui.coin3d_machine import _cad_mesh, _mesh_node
from ..ui.coin3d_viewer import _sheet_matrix
from .geometry import machine_shapes, effective_profile
from .kinematics import Pose
from .models.reference import STYLES, parts, pedal_transform
from ..ui.visual_palette import rgb

_STYLE_ROLES = {
    "reference_bed": "FoldingBedColor", "reference_beam": "FoldingBeamColor",
    "reference_punch": "FoldingPunchColor", "reference_leaf": "FoldingLeafColor",
    "reference_frame": "FoldingFrameColor", "reference_dark": "FoldingDarkColor",
    "reference_handle": "FoldingHandleColor", "reference_screw": "FoldingScrewColor",
    "bed": "FoldingBedColor", "finger": "FoldingPunchColor",
    "clamp_beam": "FoldingBeamColor", "folding_leaf": "FoldingLeafColor",
    "frame": "FoldingSideColor",
}


class FoldingScene:
    def __init__(self,viewer):
        self.viewer=viewer
        self.key=None
        self.motions={}
        self.switches={}
        self.last_transforms={}
        self.view_options=None
        self.side_nodes=[]
        self.tool_nodes=[]

    def clear(self):
        self.viewer._tool_root.removeAllChildren()
        self.viewer._tool_materials.clear()
        self.key=None
        self.motions.clear()
        self.switches.clear()
        self.last_transforms.clear()
        self.view_options=None
        self.side_nodes.clear()
        self.tool_nodes.clear()

    def update(self,profile,layout,thickness,pose,*,frame_visible=True,side_transparency=0,tool_transparency=0):
        viewer=self.viewer
        coin=viewer._coin
        profile=effective_profile(profile,layout)
        key=(profile,layout.spans,thickness,getattr(layout,"tool",None))
        if key!=self.key or viewer._tool_root.getNumChildren()==0:
            # Build the next scene before clearing the current valid scene.
            neutral=Pose("CLAMP",0.,0.,0.)
            grouped=defaultdict(list)
            if profile.visual_model in ("native_reference",):
                for part in parts(profile,layout,thickness,neutral):
                    _,layer=STYLES[part.style]
                    role=_STYLE_ROLES[part.style]
                    shade=1.
                    if part.name.startswith("Finger") and part.name[6:].isdigit():
                        shade=1. if int(part.name[6:])%2 else .76
                    # Lateral uprights, housings and their accessories must
                    # remain separate from central beams and tooling. This is
                    # only a display classification, not a collision layer.
                    if part.name.startswith(("Left","Right","frame_","CounterBalance")):
                        layer="side"
                        if role=="FoldingFrameColor":role="FoldingSideColor"
                    grouped[(part.group,role,shade,layer)].append(part.shape)
            else:
                for name,shape in machine_shapes(profile,layout,thickness,neutral):
                    kind=name.partition(":")[0]
                    if kind.startswith("frame"):kind="frame"
                    group=("clamping" if kind in ("finger","clamp_beam") else
                           "folding" if kind=="folding_leaf" else "static")
                    role=_STYLE_ROLES[kind]
                    shade=.76 if kind=="finger" and int(name.partition(":")[2])%2==0 else 1.
                    layer="side" if kind=="frame" else "die"
                    grouped[(group,role,shade,layer)].append(shape)
            root=coin.SoSeparator()
            motions={}
            switches={}
            side_nodes=[]
            tool_nodes=[]
            materials=[]
            for (group,role,shade,layer),solids in grouped.items():
                if group not in motions:
                    node=coin.SoSeparator()
                    motion=coin.SoMatrixTransform()
                    node.addChild(motion)
                    root.addChild(node)
                    motions[group]=(node,motion)
                node=motions[group][0]
                switch=coin.SoSwitch()
                switch.whichChild=coin.SO_SWITCH_ALL
                # Same CAD batching and indexed GPU meshes as press brake.
                mesh=_cad_mesh(solids,lambda v:(-v.y,v.x,v.z),
                               deflection=.5 if (profile.visual_model!="native_reference" or
                                                 (getattr(layout,"tool",None) is not None
                                                  and group=="clamping" and layer=="punch")) else 2.0)
                # Lateral parts and the review tooling need transparent passes. Retain the
                # material and switch so changing the control never retessellates.
                mesh_node=_mesh_node(coin,mesh,rgb(viewer._palette[role]))
                material=mesh_node.getChild(0)
                materials.append((material,role,shade))
                if layer=="side" or role in ("FoldingPunchColor","FoldingBedColor","FoldingLeafColor"):
                    transparency=coin.SoTransparencyType()
                    transparency.value=coin.SoTransparencyType.SORTED_OBJECT_BLEND
                    mesh_node.insertChild(transparency,0)
                    if layer=="side":side_nodes.append((switch,material))
                    else:tool_nodes.append((switch,material))
                switch.addChild(mesh_node)
                node.addChild(switch)
                switches.setdefault(layer,[]).append(switch)
            self.clear()
            for material,role,shade in materials:
                viewer._bind_color(viewer._tool_materials,material,role,shade)
            viewer._tool_root.addChild(root)
            self.motions=motions;self.switches=switches;self.key=key
            self.side_nodes=side_nodes
            self.tool_nodes=tool_nodes
        transforms={
            "clamping":RigidTransform(translation=(0.,0.,pose.clamp_lift_mm)),
            "folding":hinge_transform((0.,profile.pivot_y_mm,profile.pivot_z_mm),
                                      (1.,profile.pivot_y_mm,profile.pivot_z_mm),pose.leaf_angle_deg),
            "pedal":pedal_transform(profile,pose),
        }
        for group,tf in transforms.items():
            if group in self.motions and self.last_transforms.get(group)!=tf:
                self.motions[group][1].matrix.setValue(_sheet_matrix(
                    coin,PlacementTransform3D(tf.rotation,tf.translation)))
                self.last_transforms[group]=tf
        self.set_view_options(frame_visible,side_transparency,tool_transparency)

    def set_view_options(self,frame_visible,side_transparency,tool_transparency=0):
        """Apply display-only changes directly to existing Coin nodes."""
        options=(bool(frame_visible),max(0,min(100,int(side_transparency))),
                 max(0,min(100,int(tool_transparency))))
        if options==self.view_options:return
        coin=self.viewer._coin
        visible,percent,tool_percent=options
        if self.view_options is None or self.view_options[0]!=visible:
            for switch in self.switches.get("frame",()):
                switch.whichChild=coin.SO_SWITCH_ALL if visible else coin.SO_SWITCH_NONE
        for switch,material in self.side_nodes:
            material.transparency.setValue(percent/100.)
            switch.whichChild=coin.SO_SWITCH_ALL if visible and percent<100 else coin.SO_SWITCH_NONE
        for switch,material in self.tool_nodes:
            material.transparency.setValue(tool_percent/100.)
            switch.whichChild=coin.SO_SWITCH_ALL if tool_percent<100 else coin.SO_SWITCH_NONE
        self.view_options=options
