"""Original illustrative CAD model of a segmented manual folding brake.

Only working width, S235JR rated thickness, maximum angle, clamp lift
and weight are from the published specifications. The proportions,
individual finger widths, mechanical detail and pivot are illustrative:
this is not an OEM model, technical drawing or verified collision model.
"""
from dataclasses import dataclass
from math import degrees,atan2
from ..profile import FoldingProfile,FingerStock
from ..segments import FingerLayout
from ..kinematics import Pose
from ...core.kinematics2d.panel_kinematics import hinge_transform

MODEL_ID="xws070"
SECTION_ID="section_v2"
REFERENCE_NAME="Manual segmented folding brake — reference (unmeasured)"
# Old project snapshots contain the original preset's display label. Preserve
# the saved visual_model identifier and read old names without changing geometry.
LEGACY_REFERENCE_NAMES=("steeltec xws070","steeltec xws070 - reference",
                        "steeltec xws070 - reference (unmeasured)",
                        "steeltec xws070 - \u043f\u0440\u0438\u043c\u0435\u0440\u043d\u0430\u044f \u043c\u043e\u0434\u0435\u043b\u044c")

def neutral_reference_name(name, machine_profile):
    key=str(name).replace("—","-").replace("–","-").strip().casefold()
    if getattr(machine_profile,"visual_model",None) in (MODEL_ID,SECTION_ID) and key in LEGACY_REFERENCE_NAMES:
        return REFERENCE_NAME
    return name
SOURCE="https://www.ikh.fi/en/box-and-pan-folder-1020mmx2-5mm-steel-w-stand-xws070"
MANUAL="https://cdn.ikh.fi/products/XWS070/file/liitetiedosto1/original/view"
RATED_WIDTH_MM=1020.
RATED_THICKNESS_MM=2.5
RATED_MATERIAL="S235JR"
MAX_ANGLE_DEG=135.
CLAMP_LIFT_MM=46.
RATED_WEIGHT_KG=285.
FLOOR_Z_MM=-860.  # estimated bed-to-floor height, not published
# Eleven example segments, not the actual manufacturer's individual lengths.
EXAMPLE_LENGTHS=(25.,25.,35.,35.,50.,50.,100.,100.,150.,150.,300.)


def profile():
    return FoldingProfile(width_mm=RATED_WIDTH_MM,bed_depth_mm=170.,bed_height_mm=58.,
                          finger_depth_mm=68.,finger_height_mm=76.,finger_top_setback_mm=36.,
                          beam_depth_mm=112.,beam_height_mm=72.,clamp_opening_mm=CLAMP_LIFT_MM,
                          leaf_depth_mm=48.,leaf_height_mm=141.,leaf_gap_mm=3.,
                          pivot_y_mm=0.,pivot_z_mm=2.5,frame_width_mm=65.,frame_height_mm=170.,
                          max_angle_deg=MAX_ANGLE_DEG,nose_radius_mm=1.,min_grip_mm=12.,
                          min_flange_mm=10.,end_overhang_mm=3.,
                          capacity_material=RATED_MATERIAL,max_thickness_mm=RATED_THICKNESS_MM,
                          stock=(FingerStock(25.,2),FingerStock(35.,2),FingerStock(50.,2),
                                 FingerStock(100.,2),FingerStock(150.,2),FingerStock(300.,1)),
                          visual_model=MODEL_ID,geometry_estimated=True)


def section_profile():
    """Approximate working section from the user's dimensioned sketch.

    Interpret 212 as total upper assembly height, 69 as punch height,
    45 degrees as the inclined upper face, 25 as table projection and
    15 as folding-leaf depth. Unspecified dimensions remain illustrative.
    Existing saved xws070 profiles retain their original geometry.
    """
    from dataclasses import replace
    return replace(profile(),visual_model=SECTION_ID,
                   bed_depth_mm=25.,bed_height_mm=25.,
                   finger_depth_mm=94.,finger_height_mm=69.,
                   finger_top_setback_mm=69.,
                   beam_depth_mm=143.,beam_height_mm=143.,
                   leaf_depth_mm=15.,leaf_height_mm=35.,
                   frame_height_mm=212.)


@dataclass(frozen=True)
class VisualPart:
    name: str
    group: str
    style: str
    shape: object


# Rendering styles are intentionally independent of geometric check outcomes.
STYLES={
    "xws_body":("#a8a9a5","frame"),
    "xws_bed":("#929797","die"),
    "xws_clamp":("#a7aaa7","punch"),
    "xws_finger":("#c7cdcc","clamps"),
    "xws_leaf":("#a1a5a3","die"),
    "xws_pin":("#8e9697","frame"),
    "xws_dark":("#303335","frame"),
    "xws_handle":("#b6bcba","die"),
    "xws_grip":("#272c2d","die"),
    "xws_bolt":("#3d4141","clamps"),
    "xws_accent":("#c6a147","frame"),
    "section_bed":("#45934f","die"),
    "section_beam":("#45934f","clamps"),
    "section_punch":("#c74b39","punch"),
    "section_leaf":("#e4c03d","die"),
}


def pedal_transform(p,pose):
    drop=max(0.,min(p.clamp_opening_mm,pose.clamp_lift_mm))
    angle=degrees(atan2(.55*drop,228.))
    return hinge_transform((0.,-38.,FLOOR_Z_MM+31.),
                           (1.,-38.,FLOOR_Z_MM+31.),angle)


def parts(p,layout,thickness,pose):
    """Native preview assemblies, connected to the same simulated clamp and
    hinge transforms. Details sit on the estimated envelopes; added visual
    accessories are not a substitute for measured machine collision geometry.
    """
    if p.visual_model==SECTION_ID:
        from ..geometry import machine_shapes
        result=[]
        for name,shape in machine_shapes(p,layout,thickness,pose):
            if name.startswith("finger:"):
                label=f"Finger{int(name.split(':')[1]):02d}"
                group,style="clamping","section_punch"
            elif name=="clamp_beam":
                label,group,style="ClampingBeam","clamping","section_beam"
            elif name=="folding_leaf":
                label,group,style="FoldingBeam","folding","section_leaf"
            elif name=="bed":
                label,group,style="BedBeam","static","section_bed"
            else:
                label,group,style=name,"static","xws_body"
            result.append(VisualPart(label,group,style,shape))
        return tuple(result)
    import FreeCAD as App
    import Part
    from ..geometry import _box,_prism,effective_profile
    p=effective_profile(p,layout)
    from ...core.kinematics2d.native_bend_solid_3d import _apply_rigid_transform

    out=[]
    lo,hi=-p.width_mm/2,p.width_mm/2
    xs=(lo-p.frame_width_mm/2,hi+p.frame_width_mm/2)
    width=p.width_mm
    t=thickness
    floor=FLOOR_Z_MM
    hinge=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                          (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
    def V(x,y,z):return App.Vector(x,y,z)
    def add(name,group,style,shape):
        if isinstance(shape,(tuple,list)):
            for i,solid in enumerate(shape,1):add(name+f"_{i:02d}",group,style,solid)
            return
        if group=="folding":shape=_apply_rigid_transform(shape,hinge,App)
        elif group=="pedal" and pose.clamp_lift_mm:shape=_apply_rigid_transform(shape,pedal_transform(p,pose),App)
        elif group=="clamping" and pose.clamp_lift_mm:
            shape=shape.copy();shape.translate(V(0,0,pose.clamp_lift_mm))
        out.append(VisualPart(name,group,style,shape))
    def box(x0,x1,y0,y1,z0,z1):
        return _box(x0,x1,y0,y1,z0,z1)
    def cylinder(r,a,b):
        av,bv=V(*a),V(*b);d=bv-av
        return Part.makeCylinder(r,d.Length,av,d)
    def tube_path(points,r):
        return tuple([cylinder(r,a,b) for a,b in zip(points,points[1:])]+
                     [Part.makeSphere(r,V(*point)) for point in points[1:-1]])
    def sleeve(x0,x1,y,z,r):
        return cylinder(r,(x0,y,z),(x1,y,z))

    # Permanent beam/bed and side uprights, then floor stand and rear feet.
    add("BedBeam","static","xws_bed",box(lo,hi,-p.bed_depth_mm,0.,-p.bed_height_mm,0.))
    add("BedFrontStrip","static","xws_finger",box(lo,hi,-9.,0.,-14.,0.))
    for label,x in zip(("Left","Right"),xs):
        l,r=x-p.frame_width_mm/2,x+p.frame_width_mm/2
        add(label+"Stand","static","xws_body",box(l,r,-125.,-40.,floor+35.,-p.bed_height_mm))
        add(label+"BaseFoot","static","xws_dark",box(l-12,r+12,-365.,60.,floor,floor+31.))
        add(label+"SideHousing","static","xws_body",_prism(l,r,(
            (-135.,-170.),(32.,-170.),(32.,-15.),(18.,58.),(-15.,p.frame_height_mm),
            (-132.,p.frame_height_mm))))
        add(label+"LowerHousingPin","static","xws_pin",sleeve(l-5,r+5,-30.,-151.,14.))
        add(label+"FoldingHinge","static","xws_pin",sleeve(l-12,r+12,p.pivot_y_mm,p.pivot_z_mm,29.))
        for z in (-85.,42.,125.):
            add(label+"Fastener"+str(int(z+100)),"static","xws_bolt",
                sleeve(l-3,r+3,-28.,z,4.6))
        # Threaded pressure adjustment and a dark hand knob. The screw is
        # part of the top assembly and accompanies its visual lift.
        add(label+"AdjustmentCollar","clamping","xws_pin",
            cylinder(21.,(x,-78.,t+p.finger_height_mm+p.beam_height_mm-14.),
                       (x,-78.,t+p.finger_height_mm+p.beam_height_mm+4.)))
        add(label+"PressureScrew","clamping","xws_pin",
            cylinder(10.,(x,-78.,t+p.finger_height_mm+p.beam_height_mm),
                       (x,-78.,t+p.finger_height_mm+p.beam_height_mm+34.)))
        add(label+"PressureKnob","clamping","xws_dark",
            cylinder(35.,(x,-78.,t+p.finger_height_mm+p.beam_height_mm+30.),
                       (x,-78.,t+p.finger_height_mm+p.beam_height_mm+40.)))
        # Mechanical linkage is visual only, not a force/spring model.
        add(label+"PedalLink","static","xws_pin",
            cylinder(8.,(x,-70.,floor+48.),(x,-70.,-p.bed_height_mm-25.)))

    # Clamping beam has the characteristic sloping top/front of the photo.
    z=t+p.finger_height_mm
    front=-p.finger_top_setback_mm
    rear=front-p.beam_depth_mm
    add("ClampingBeam","clamping","xws_clamp",_prism(lo,hi,(
        (rear,z),(front,z),(front-4.,z+p.beam_height_mm*.55),
        (rear+24.,z+p.beam_height_mm),(rear,z+p.beam_height_mm))))
    add("ClampingBeamLip","clamping","xws_pin",box(lo,hi,front-13.,front-2.,z-5.,z+8.))
    tool=getattr(layout,"tool",None)
    for i,(l,r) in enumerate(layout.spans,1):
        if tool is not None:
            # Custom fingers are the same native solids as those screened for
            # clearance, not approximated by a decorative seam or fake bolt.
            from ..tool_library import tool_shape
            add(f"Finger{i:02d}","clamping","xws_finger",tool_shape(tool,l,r,t))
            continue
        # The thin offset is only a seam in the rendering; the collision
        # envelope and assigned coverage retain the actual continuous lengths.
        inset=min(.55,(r-l)*.015)
        l+=inset;r-=inset
        add(f"Finger{i:02d}","clamping","xws_finger",_prism(l,r,(
            (-p.finger_depth_mm,t),(0.,t),
            (-p.finger_top_setback_mm,t+p.finger_height_mm),
            (-p.finger_depth_mm,t+p.finger_height_mm))))
        num=max(1,int((r-l)/75.))
        for j in range(num):
            x=l+(r-l)*(j+.5)/num
            yf=-p.finger_top_setback_mm*.75
            zf=t+p.finger_height_mm*.75
            add(f"Finger{i:02d}Bolt{j+1}","clamping","xws_bolt",
                cylinder(min(5.,(r-l)/5.),(x,yf-2.,zf),(x,yf+4.,zf+2.)))

    # Apron: flat working lip and deep front plate; both handles swing with it.
    yf=p.leaf_gap_mm;ye=yf+p.leaf_depth_mm
    add("FoldingBeam","folding","xws_leaf",box(lo,hi,yf,ye,-p.leaf_height_mm,0.))
    add("FoldingBlade","folding","xws_finger",box(lo,hi,yf,ye+2.,-17.,0.))
    add("FoldingApronRib","folding","xws_body",
        box(lo+10.,hi-10.,ye-1.,ye+10.,-p.leaf_height_mm+12.,-28.))
    # Photo has two bent metal handles with short inward dark grips.
    for sign,label in ((-1,"Left"),(1,"Right")):
        x=sign*width*.395
        mid=x-sign*47.
        end=mid-sign*115.
        points=((x,ye-4.,-p.leaf_height_mm+9.),
                (x,ye+43.,-p.leaf_height_mm-66.),
                (mid,ye+63.,-p.leaf_height_mm-158.),
                (end,ye+63.,-p.leaf_height_mm-158.))
        add(label+"Handle","folding","xws_handle",tube_path(points,12.5))
        add(label+"RubberGrip","folding","xws_grip",
            cylinder(16.,(end,ye+63.,-p.leaf_height_mm-158.),
                         (end+sign*86.,ye+63.,-p.leaf_height_mm-158.)))
    add("CrowningTieRod","folding","xws_dark",sleeve(lo+80.,hi-80.,ye+10.,-p.leaf_height_mm-69.,8.5))
    # Side-mounted counterbalance and angle stop. Dimensions approximate.
    cx=xs[1]+p.frame_width_mm/2+46.
    add("CounterbalanceArm","folding","xws_pin",tube_path(
        [(xs[1],p.pivot_y_mm,p.pivot_z_mm),(cx,p.pivot_y_mm,p.pivot_z_mm),
         (cx,p.pivot_y_mm+24.,-265.),(cx,p.pivot_y_mm+72.,-515.)],13.))
    add("Counterweight","folding","xws_body",cylinder(34.,
        (cx,p.pivot_y_mm+72.,-515.),(cx,p.pivot_y_mm+27.,-272.)))
    x=xs[0]-p.frame_width_mm/2-12.
    add("AngleStop","static","xws_dark",sleeve(x-32.,x+8.,p.pivot_y_mm,p.pivot_z_mm,27.))
    add("AngleStopKnob","static","xws_dark",sleeve(x-49.,x-27.,p.pivot_y_mm,p.pivot_z_mm,21.))

    # Lower foot pedal with central wide tread. Shown at a representative
    # position; pedal motion is visual and not a linkage/load calculation.
    pedal_z=floor+45.
    y0=-38.; y1=190.
    for label,x in zip(("Left","Right"),xs):
        add(label+"PedalArm","pedal","xws_dark",tube_path(
            [(x,y0,floor+31.),(x,y1-44.,pedal_z),(x*.33,y1,pedal_z)],15.))
    add("PedalCrossbar","pedal","xws_dark",box(-width*.22,width*.22,y1-20,y1+12,pedal_z-21.,pedal_z))
    add("FootTread","pedal","xws_dark",box(-width*.24,width*.24,y1-32.,y1+58.,pedal_z,pedal_z+8.))
    for j in range(13):
        xx=-width*.215+j*width*.43/12
        add(f"TreadRib{j+1:02d}","pedal","xws_pin",
            box(xx-2.,xx+2.,y1-24.,y1+50.,pedal_z+8.,pedal_z+9.8))
    add("PedalLockTab","pedal","xws_dark",box(-28.,28.,y1-60.,y1-22.,pedal_z+8.,pedal_z+30.))
    return tuple(out)


def full_layout(p=None):
    p=p or profile()
    return FingerLayout(tuple(reversed(EXAMPLE_LENGTHS)),-p.width_mm/2,0.)


def make_document(path=None):
    """Native FCStd with four independent editable part groups.
    No Python Proxy on the saved document and no external assets required.
    """
    import FreeCAD as App
    p=profile()
    doc=App.newDocument("Manual_Segmented_Folding_Brake_Reference")
    groups={}
    for key,label in (("static","01 Frame and bed"),("clamping","02 Clamping assembly"),
                      ("folding","03 Folding leaf and handles"),("pedal","04 Foot pedal")):
        group=doc.addObject("App::Part","XWS_"+key)
        group.Label=label
        groups[key]=group
    metadata=doc.addObject("App::FeaturePython","ReferenceData")
    metadata.Label="Reference data — approximate, not machine-certified"
    for key,value,typ,label in (
        ("Model",REFERENCE_NAME,"App::PropertyString","Reference machine"),
        ("WorkingWidth",RATED_WIDTH_MM,"App::PropertyLength","Published working width"),
        ("RatedThickness",RATED_THICKNESS_MM,"App::PropertyLength","Rated thickness for S235JR only"),
        ("RatedMaterial",RATED_MATERIAL,"App::PropertyString","Published rated material"),
        ("MaximumAngle",MAX_ANGLE_DEG,"App::PropertyAngle","Published maximum bend angle"),
        ("ClampLift",CLAMP_LIFT_MM,"App::PropertyLength","Published clamp lift"),
        ("RatedWeight",RATED_WEIGHT_KG,"App::PropertyFloat","Published weight in kg"),
        ("SourceURL",SOURCE,"App::PropertyString","Published specifications"),
        ("ManualURL",MANUAL,"App::PropertyString","Operator manual"),
        ("EstimatedFingerWidths",list(reversed(EXAMPLE_LENGTHS)),"App::PropertyFloatList","Illustrative only, not measured"),
        ("EstimatedHinge",App.Vector(0,p.pivot_y_mm,p.pivot_z_mm),"App::PropertyVector","Approximate hinge position"),
        ("Caution","Illustrative recreation. Only rated specifications are verified. No manufacturing, collision or load certification.",
         "App::PropertyString","Important limitations")):
        metadata.addProperty(typ,key,"Folding brake reference",label)
        setattr(metadata,key,value)
        metadata.setEditorMode(key,1)
    for part in parts(p,full_layout(p),1.5,Pose("CLAMP",0.,0.,0.)):
        obj=doc.addObject("Part::Feature",part.name)
        obj.Label=part.name
        obj.Shape=part.shape
        groups[part.group].addObject(obj)
        if hasattr(obj,"ViewObject") and obj.ViewObject is not None:
            rgb=STYLES[part.style][0][1:]
            obj.ViewObject.ShapeColor=tuple(int(rgb[i:i+2],16)/255 for i in (0,2,4))
    doc.recompute()
    if path:doc.saveAs(str(path))
    return doc
