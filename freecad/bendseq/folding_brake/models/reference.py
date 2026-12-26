"""Native CAD-backed segmented folding brake reference.

Only bundled, authored FCStd BReps are read, without opening a FreeCAD
document or executing proxies. The editable file is also available directly.
Unmarked clearances and all mounting/strength assumptions remain unverified.
"""
from dataclasses import dataclass
from functools import lru_cache
from math import cos,sin,radians,degrees,atan2
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree
from ..profile import FoldingProfile,FingerStock
from ..segments import FingerLayout
from ..kinematics import Pose
from ...core.kinematics2d.panel_kinematics import hinge_transform

MODEL_ID="native_reference"
LEGACY_IDS=("xws070","section_v2")
REFERENCE_NAME="Manual segmented folding brake - reference (unmeasured)"
ASSET=Path(__file__).with_name("ManualFoldingBrake.FCStd")
STOCK=(25.,30.,35.,40.,45.,50.,75.,100.,150.,200.,270.)
# The working outline is the authored native model's 44-degree section.
# These values are shared by the generated punch template and UI.
_A=radians(44.)
D=125*cos(_A)
H=125*sin(_A)
SETBACK=77*cos(_A)

def profile():
    return FoldingProfile(width_mm=1020.,bed_depth_mm=60.,bed_height_mm=62.,
        finger_depth_mm=D,finger_height_mm=H,finger_top_setback_mm=SETBACK,
        beam_depth_mm=220.-(77*cos(_A)+24*sin(_A)),
        beam_height_mm=(220.-29*sin(_A))*sin(_A)/cos(_A)+29*(-cos(_A))-25.,
        clamp_opening_mm=47.,leaf_depth_mm=15.,leaf_height_mm=145.,leaf_gap_mm=0.,
        pivot_y_mm=0.,pivot_z_mm=2.5,frame_width_mm=65.,frame_height_mm=167.,
        max_angle_deg=135.,nose_radius_mm=1.,min_grip_mm=12.,min_flange_mm=10.,
        end_overhang_mm=3.,max_thickness_mm=2.5,
        stock=tuple(FingerStock(w,1) for w in STOCK),
        visual_model=MODEL_ID,geometry_estimated=True)

def neutral_reference_name(name,machine_profile):
    key=str(name).replace("–","-").replace("—","-").strip().casefold()
    if getattr(machine_profile,"visual_model",None) in (MODEL_ID,*LEGACY_IDS) and (
            key.startswith("steeltec ") or key==REFERENCE_NAME.casefold()):
        return REFERENCE_NAME
    return name

def full_layout(p):
    lengths=tuple(s.length_mm for s in p.stock for _ in range(s.count))
    return FingerLayout(lengths,-sum(lengths)/2,0.)

@lru_cache(maxsize=1)
def _asset():
    import Part
    with ZipFile(ASSET) as archive:
        doc=ElementTree.fromstring(archive.read("Document.xml"))
        types={o.get("name"):o.get("type") for o in doc.findall("./Objects/Object")}
        out={}
        for obj in doc.findall("./ObjectData/Object"):
            name=obj.get("name")
            if types.get(name) not in ("PartDesign::Body","Part::Feature"):
                continue
            node=obj.find("./Properties/Property[@name='Shape']/Part")
            if node is None:continue
            shape=Part.Shape()
            shape.importBrepFromString(archive.read(node.get("file")).decode("ascii"))
            if shape.isNull() or not shape.isValid() or shape.Volume<=0:
                raise ValueError("Invalid bundled folding model: "+name)
            out[name]=shape
    if not {"BedProfile","ClampProfile","FoldingBlade","FoldingApron","Finger01","LeftSideHousing","RightSideHousing"} <= out.keys():
        raise ValueError("Incomplete bundled folding model")
    return out

def _copy(name,dx=0.,dy=0.,dz=0.):
    import FreeCAD as App
    shape=_asset()[name].copy()
    if dx or dy or dz:shape.translate(App.Vector(dx,dy,dz))
    return shape

def punch_outline():
    # Coordinates in machine Y/Z, nose at Y=0, Z=0.
    return ((0.,0.),(-SETBACK,77*sin(_A)),(-D,H),
            (-(SETBACK+24*sin(_A)),77*sin(_A)-24*cos(_A)),(-57.,32.),(-15.,0.))

def reference_finger(lo,hi,z):
    from ..geometry import _prism
    for i,w in enumerate(STOCK,1):
        if abs(hi-lo-w)<1e-6:
            name=f"Finger{i:02d}"
            bb=_asset()[name].BoundBox
            return _copy(name,dx=lo-bb.XMin,dz=z-bb.ZMin)
    return _prism(lo,hi,tuple((y,h+z) for y,h in punch_outline()))

@lru_cache(maxsize=1)
def _leaf():
    shape=_copy("FoldingBlade").fuse(_copy("FoldingApron")).removeSplitter()
    if shape.isNull() or not shape.isValid() or shape.Volume<=0:
        raise ValueError("Invalid native folding leaf")
    return shape

def machine_shapes(p,layout,thickness,pose):
    import FreeCAD as App
    from ..tool_library import tool_shape
    from ...core.kinematics2d.native_bend_solid_3d import _apply_rigid_transform
    z=thickness+pose.clamp_lift_mm
    shapes=[("bed",_copy("BedProfile"))]
    for i,(lo,hi) in enumerate(layout.spans,1):
        finger=reference_finger(lo,hi,z) if layout.tool is None else tool_shape(layout.tool,lo,hi,z)
        shapes.append((f"finger:{i}",finger))
    # The upper beam is never resized or shifted to match arbitrary tooling.
    shapes.append(("clamp_beam",_copy("ClampProfile",dz=z)))
    leaf=_leaf().copy()
    hinge=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                         (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
    shapes.append(("folding_leaf",_apply_rigid_transform(leaf,hinge,App)))
    shapes.extend((("frame_left",_copy("LeftSideHousing")),
                   ("frame_right",_copy("RightSideHousing"))))
    return tuple(shapes)

@dataclass(frozen=True)
class VisualPart:
    name:str
    group:str
    style:str
    shape:object

STYLES={
    "reference_bed":("#45934f","die"),
    "reference_beam":("#45934f","clamps"),
    "reference_punch":("#c74b39","punch"),
    "reference_leaf":("#e4c03d","die"),
    "reference_frame":("#345f93","frame"),
    "reference_dark":("#303335","frame"),
    "reference_handle":("#a9b5b9","die"),
    "reference_screw":("#9b9fa4","clamps"),
}

def pedal_transform(p,pose):
    angle=degrees(atan2(.55*pose.clamp_lift_mm,228.))
    return hinge_transform((0.,-85.,-860.),(1.,-85.,-860.),angle)

def parts(p,layout,thickness,pose):
    import FreeCAD as App
    from ...core.kinematics2d.native_bend_solid_3d import _apply_rigid_transform
    result=[]
    for name,shape in machine_shapes(p,layout,thickness,pose):
        if name.startswith("finger:"):
            label=f"Finger{int(name.split(':')[1]):02d}"
            group,style="clamping","reference_punch"
        elif name=="clamp_beam":label,group,style="ClampingBeam","clamping","reference_beam"
        elif name=="folding_leaf":label,group,style="FoldingBeam","folding","reference_leaf"
        elif name=="bed":label,group,style="BedBeam","static","reference_bed"
        else:label,group,style=name,"static","reference_frame"
        result.append(VisualPart(label,group,style,shape))
    excluded={"BedProfile","ClampProfile","FoldingBlade","FoldingApron","LeftSideHousing","RightSideHousing"}
    hinge=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                         (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
    for name in _asset():
        if name in excluded or name.startswith("Finger"):continue
        axis_part=any(t in name for t in ("HingePin","HingeCollar","AngleStop"))
        shape=_copy(name,dy=p.pivot_y_mm if axis_part else 0.,
                    dz=p.pivot_z_mm if axis_part else 0.)
        if name.endswith(("PressureScrew","Knob")) and "AngleStop" not in name:
            group,style="clamping","reference_screw"
            shape.translate(App.Vector(0,0,thickness+pose.clamp_lift_mm))
        elif any(t in name for t in ("Handle","Grip","CounterBalance","CrossBrace")):
            group,style="folding","reference_handle"
            shape=_apply_rigid_transform(shape,hinge,App)
        elif "Pedal" in name or name.endswith("Link"):
            group,style="pedal","reference_dark"
            shape=_apply_rigid_transform(shape,pedal_transform(p,pose),App)
        else:
            group,style="static","reference_dark" if "Foot" in name or "Knob" in name else "reference_frame"
        result.append(VisualPart(name,group,style,shape))
    return tuple(result)
