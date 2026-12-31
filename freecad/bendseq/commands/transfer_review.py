"""On-demand sampled part transfer. Never supplies a machine clearance verdict."""
from dataclasses import dataclass
from math import ceil, degrees, dist, isfinite, sqrt
from ..core.kinematics2d.workpiece_placement_3d import PlacementTransform3D


@dataclass
class Frame:
    sheet: tuple
    tools: tuple
    anchor: object


@dataclass
class Witness:
    phase: str
    fraction: float
    panel: str
    obstacle: str
    gap: float
    points: tuple
    common: object
    sheet: object
    tool: object


def _frame(sheet, machine, state, transform, fixed):
    root = state.transforms[fixed]
    tf = PlacementTransform3D(root.rotation,root.translation).then(transform)
    return Frame(tuple(sheet), tuple(machine), PlacementTransform3D(tf.rotation, tf.translation))


def endpoint(panel,index,outgoing):
    return next(frames(panel,index,outgoing))[2]


def frames(panel, index, outgoing=None):
    """Use the exact end of release or the incoming start of approach."""
    from .collision_identity import verify_source
    verify_source(panel)
    session = panel.session
    steps = session.controller.operation_steps
    key = steps[index].operation_id
    mode = getattr(panel, "_folding_mode", None)
    if mode is not None:
        from ..folding_brake.geometry import Geometry
        from ..folding_brake.kinematics import cycle
        layout = mode.layouts.get(key)
        if layout is None:
            raise ValueError(key + " · unassigned")
        g = Geometry(session, steps, index, mode.profile, layout, prior_layouts=mode.layouts)
        step = getattr(getattr(mode,"collision_settings",None),"step_deg",5.)
        poses = cycle(g.start,g.target,mode.profile.clamp_opening_mm,step)
        for i,pose in enumerate(poses):
            if outgoing is not None and i!=(len(poses)-1 if outgoing else 0):
                continue
            sheet,machine = g.collision_at(pose)
            yield pose.phase,i/(len(poses)-1),_frame(sheet,machine,g.state,g.pose_transform,session.fixed_panel)
        return

    import FreeCAD as App
    from ..core.kinematics2d.mesh_sequence_screen import _native_tools
    from ..core.kinematics2d.panel_kinematics import FoldState
    from ..core.kinematics2d.native_bend_solid_3d import build_multi_bend_sheet_components, _apply_rigid_transform
    from ..core.kinematics2d.native_tool_loader import set_punch_ram_z
    from ..core.kinematics2d.station_cad import clamp_obstacle
    from ..bcode.workspace import assignments
    from ..ui.localization import tr
    if not panel._current_mesh_evidence(content=True):
        raise ValueError(tr("run_mesh_again_for_the_current_part_and_tooling"))
    motion = panel._bcode_motion.get(key, ())
    if not motion or motion[-1]["phase"].upper()!="RETRACT" or motion[-1]["fraction"]!=1:
        raise ValueError(key + " · " + tr("the_check_is_incomplete"))
    state = FoldState(session.graph,session.fixed_panel)
    for step in steps[:index]:
        state.set_angle(step.bend_id,step.target_angle_deg)
    bid = steps[index].bend_id
    setup = assignments(panel,verify=True).get(key,panel.tooling_setup)
    length = setup.length_override_mm or dist(*state.bends[bid].axis_xyz)
    tools = dict(_native_tools(setup,length if setup.match_active_bend_length else None))
    clamps = panel._virtual_clamps()
    if setup.station_layout or getattr(clamps,"centres_mm",()):
        tools["clamps"] = clamp_obstacle(setup,tools["punch"],clamps)
    # Reuse source prisms and unchanged sheet shapes across ram heights.
    panels,zones = {},{}
    last = sheet = None
    samples = motion if outgoing is None else [motion[-1 if outgoing else 0]]
    for sample in samples:
        state.set_angle(bid,sample["angle_deg"])
        tf = PlacementTransform3D(sample["rotation"], sample["translation_mm"])
        if last!=(sample["angle_deg"],tf):
            parts = build_multi_bend_sheet_components(state,session.panel_build,
                        panel_prism_cache=panels,zone_shape_cache=zones)
            sheet = tuple((name, _apply_rigid_transform(shape,tf,App)) for name,shape in parts.named_shapes())
            last = (sample["angle_deg"],tf)
        machine = tuple((k,(tool if k=="die" else set_punch_ram_z(tool,sample["ram_z_mm"])).machine_shape)
                        for k,tool in tools.items())
        yield sample["phase"],sample["fraction"],_frame(sheet,machine,state,tf,session.fixed_panel)


def cycle_gaps(panel,index,pulse):
    """Minimum observed per obstacle and phase, including expected forming contacts."""
    results = {}
    count = 0
    for phase,fraction,frame in frames(panel,index):
        pulse()
        measure(frame,phase,fraction,results.setdefault(phase,{}),pulse)
        count += 1
    return count,[row for group in results.values() for row in group.values()]


def box_gap(a,b):
    return sqrt(sum(max(0.,getattr(a,c+"Min")-getattr(b,c+"Max"),
                           getattr(b,c+"Min")-getattr(a,c+"Max"))**2 for c in "XYZ"))


def measure(frame, phase, fraction, best, pulse):
    closest = float("inf")
    if not frame.sheet or not frame.tools:
        raise ValueError("Missing sheet or obstacle geometry")
    for tool_id,tool in frame.tools:
        limit = best[tool_id].gap if tool_id in best else float("inf")
        for panel_id,part in frame.sheet:
            pulse()
            bound = box_gap(part.BoundBox,tool.BoundBox)
            if bound > max(limit,2.):
                closest = min(closest,bound)
                continue
            gap, pairs, _ = part.distToShape(tool)
            if not pairs or not isfinite(gap) or gap<0:
                raise ValueError("Invalid OCC distance")
            closest = min(closest,gap)
            if gap>limit:
                continue
            common = None
            if gap<=1e-7:
                result = part.common(tool)
                if not result.isNull() and result.Volume>1e-7:
                    common = result
            old = best.get(tool_id)
            if old and (old.common is not None or (common is None and old.gap<=gap)):
                continue
            best[tool_id] = Witness(phase,fraction,panel_id,tool_id,gap,
                                    tuple(tuple(p) for p in pairs[0]),common,part,tool)
            limit = gap
    return closest


def _moved(frame, pose, obstacles):
    rows = []
    for key, shape in frame.sheet:
        placed = shape.copy()
        placed.Placement = pose.multiply(shape.Placement)
        rows.append((key,placed))
    return Frame(tuple(rows),obstacles,frame.anchor)


def _placement(tf):
    import FreeCAD as A
    matrix = A.Matrix()
    for i,row in enumerate(tf.rotation,1):
        for j,value in enumerate(row,1):
            setattr(matrix,f"A{i}{j}",value)
    return A.Placement(A.Vector(*tf.translation),A.Rotation(matrix))


def _bounds(rows):
    import FreeCAD as A
    box = A.BoundBox()
    for _,shape in rows:
        box.add(shape.BoundBox)
    return box


def legs(start, end, lift):
    """Translate toward +Y, reorient in front of both setups, then insert."""
    import FreeCAD as A
    box = _bounds(start.sheet)
    at = box.Center
    front = _bounds(start.tools).YMax
    span = box.DiagonalLength
    delta = A.Placement()
    if end:
        delta = _placement(start.anchor.inverse().then(end.anchor))
        # A discontinuous hand-off (e.g. incompatible partial forming side)
        # cannot be represented as a rigid transfer.
        landed = dict(_moved(start,delta,end.tools).sheet)
        for key,shape in end.sheet:
            if key not in landed or (landed[key].CenterOfMass-shape.CenterOfMass).Length>0.02:
                raise ValueError("Inconsistent transition geometry · "+key)
        if len(landed)!=len(end.sheet):
            raise ValueError("Inconsistent transition topology")
        front = max(front,_bounds(end.tools).YMax)
    out = max(front+span*.5+25,at.y+25,delta.multVec(at).y+25)
    raised = at+A.Vector(0,0,lift)
    away = A.Vector(at.x,out,raised.z)
    identity = A.Rotation()
    yield "LIFT",at,raised,identity,identity,start.tools
    yield "OUT",raised,away,identity,identity,start.tools
    if end:
        target = delta.multVec(at)
        above = target+A.Vector(0,0,lift)
        turned = A.Vector(above.x,out,above.z)
        yield "TURN",away,turned,identity,delta.Rotation,end.tools
        yield "IN",turned,above,delta.Rotation,delta.Rotation,end.tools
        yield "SET",above,target,delta.Rotation,delta.Rotation,end.tools


def review(start, end=None, lift=1., pulse=lambda:None):
    """Adaptive samples, including both endpoints. Never interpolate a bent sheet."""
    import FreeCAD as A
    if not isfinite(lift) or lift<0:
        raise ValueError("Invalid lift")
    center = _bounds(start.sheet).Center
    rows = []
    count = 0
    for phase,a,b,r0,r1,obstacles in legs(start,end,lift):
        best = {}
        angle = degrees((r1*r0.inverted()).Angle)
        travel = (b-a).Length + _bounds(start.sheet).DiagonalLength*.5*angle*3.141592653589793/180.
        n = max(1,ceil((b-a).Length/12),ceil(angle/5))
        t = 0.
        while True:
            pulse()
            pos = a+(b-a)*t
            rot = r0.slerp(r1,t) if angle>1e-8 else r0
            moved = _moved(start,A.Placement(pos-rot.multVec(center),rot),obstacles)
            gap = measure(moved,phase,t,best,pulse)
            count += 1
            if t>=1:
                break
            # A coarse interval may span a thin obstacle even when its
            # endpoints are clear. Limit the step by measured separation.
            stride = min(1./n, max(.5, gap*.8)/max(travel,.5))
            t = min(1.,t+stride)
            if t>1.-1e-10:
                t=1.
        rows.extend(best.values())
    return count, rows
