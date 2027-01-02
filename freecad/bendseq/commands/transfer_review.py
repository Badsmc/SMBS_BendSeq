"""On-demand sampled part transfer. Never supplies a machine clearance verdict."""
from .machine_backend import backend
from dataclasses import dataclass
from contextlib import contextmanager
from math import dist, isfinite, sqrt, sin, pi
from ..core.kinematics2d.workpiece_placement_3d import PlacementTransform3D


@dataclass
class Frame:
    sheet: tuple
    tools: tuple
    anchor: object
    angle: float = None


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
    angle: float = None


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
    yield from backend(panel).frames(index, outgoing)


def _press_frames(panel, index, outgoing):
    session = panel.session
    steps = session.controller.operation_steps
    key = steps[index].operation_id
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
        frame = _frame(sheet,machine,state,tf,session.fixed_panel)
        frame.angle = sample["angle_deg"]
        yield sample["phase"],sample["fraction"],frame


def cycle_gaps(panel,index,pulse):
    """Minimum observed per obstacle and phase, including expected forming contacts."""
    results = {}
    count = 0
    with numeric_work(pulse) as ordered:
        for phase,fraction,frame in frames(panel,index):
            pulse()
            measure(frame,phase,fraction,results.setdefault(phase,{}),pulse,ordered,frame.angle)
            count += 1
    return count,[row for group in results.values() for row in group.values()]


def _bounds_tuple(shape):
    b = shape.BoundBox
    box = (b.XMin,b.YMin,b.ZMin,b.XMax,b.YMax,b.ZMax)
    if not all(map(isfinite,box)) or any(box[i]>box[i+3] for i in range(3)):
        raise ValueError("Invalid CAD bounds")
    return box


def _rank(box,parts,stop=None):
    # Pure numbers only. Visit near panels first to tighten the OCC bound.
    from concurrent.futures import CancelledError
    distances = []
    for j,b in enumerate(parts):
        if stop is not None and j % 128 == 0 and stop():
            raise CancelledError
        distances.append((sqrt(sum(max(0.,box[i]-b[i+3],b[i]-box[i+3])**2 for i in range(3))),j))
    return sorted(distances)


@contextmanager
def numeric_work(pulse):
    """Large groups use one worker. Qt, Coin and all shape access stay on the owner."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    stopped = Event()
    worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix="BendSeqDistances")
    try:
        def ordered(frame):
            parts = tuple(_bounds_tuple(shape) for _,shape in frame.sheet)
            boxes = tuple(_bounds_tuple(shape) for _,shape in frame.tools)
            if len(parts)*len(boxes)<256:
                for box in boxes:
                    yield _rank(box,parts)
                return
            # At most eight sorted arrays in flight regardless of tooling size.
            for first in range(0,len(boxes),8):
                futures = [worker.submit(_rank,box,parts,stopped.is_set) for box in boxes[first:first+8]]
                try:
                    for future in futures:
                        while True:
                            pulse()
                            try:
                                result = future.result(timeout=.015)
                                break
                            except TimeoutError:
                                if future.done():
                                    result = future.result()
                                    break
                        yield result
                finally:
                    for future in futures:
                        future.cancel()
        yield ordered
    finally:
        # A cancelled/closed review must not wait for all queued rankings.
        # The running pure-numeric batch checks the stop flag periodically.
        stopped.set()
        worker.shutdown(wait=True,cancel_futures=True)


# Private adaptive decision: never a measured clearance or viewer witness.
_REFINE_NO_WITNESS = object()


class TranslationUpperBounds:
    """Reuse exact CAD witness points to upper-bound a later relative distance.

    A pair of points on the same immutable two solids remains a valid distance
    upper bound under pure translation. This can only prove that an interval
    must still be refined/open (never that it is clear). Keep a conservative
    native/numerical margin and require the retained minimum to be zero.
    """
    def __init__(self):
        self.pairs = {}
        self.valid = {}
        self.hits = 0

    def _margin(self,source,tool):
        key=id(source),id(tool)
        if key in self.valid:return self.valid[key][2]
        margin=None
        try:
            if all(shape.ShapeType=="Solid" and shape.isClosed() and shape.isValid()
                   for shape in (source,tool)):
                tolerances=[float(s.getTolerance(1)) for s in (source,tool)]
                if all(isfinite(t) and 0<=t<=1. for t in tolerances):
                    margin=sum(max(1e-4,4*t) for t in tolerances)
        except (ValueError,TypeError,AttributeError,RuntimeError,OverflowError):pass
        if len(self.valid)<128:self.valid[key]=source,tool,margin
        return margin

    def remember(self,source,tool,relative,points):
        if not points or len(points)!=2 or self._margin(source,tool) is None:return
        a,b=points
        if not all(isfinite(x) and abs(x)<=1e7 for x in (*a,*b,*relative.translation)):return
        key=id(source),id(tool)
        if key not in self.pairs and len(self.pairs)>=128:return
        rows=self.pairs.setdefault(key,[])
        entry=(relative.rotation,relative.translation,tuple(a),tuple(b))
        if not rows or rows[-1]!=entry:
            rows.append(entry)
            if len(rows)>128:rows.pop(0)

    def forces_refinement(self,source,tool,relative,radius):
        margin=self._margin(source,tool)
        if margin is None or not isfinite(radius) or radius<=margin:return False
        projected=[]
        for rotation,old,a,b in reversed(self.pairs.get((id(source),id(tool)),())):
            if rotation!=relative.rotation:continue
            move=tuple(x-y for x,y in zip(relative.translation,old))
            point=tuple(x+d for x,d in zip(a,move))
            guard=margin+1e-11*max(1.,*(abs(v) for v in (*point,*b,*relative.translation)))
            if dist(point,b)+guard<radius:
                self.hits+=1
                return True
            if len(projected)<2 and all(point!=v[0] for v in projected):
                projected.append((point,guard))
        # A vertex on the moving solid is itself a witness candidate.
        # Native point-to-tool distance avoids expensive curved-solid
        # extrema. It may only force refinement, never certify clearance.
        if projected:
            try:
                import FreeCAD as A
                import Part
                for point,guard in projected:
                    gap,pairs,_=Part.Vertex(A.Vector(*point)).distToShape(tool)
                    if pairs and isfinite(gap) and gap>=0 and gap+guard<radius:
                        self.hits+=1
                        return True
            except (ValueError,TypeError,AttributeError,RuntimeError,OverflowError):pass
        return False


def probe(part,tool,phase,t,name,kind,threshold=1e-7,angle=None,*,overlap_only=False,distance_index=None,known_minimum=False,source_shape=None,decision_refine=False):
    """Boundary distance alone is insufficient when one solid encloses another."""
    from ..core.kinematics2d.trajectory_sampling import separation
    common = None
    volume = 0.
    if separation(_bounds_tuple(part),_bounds_tuple(tool)) <= 1e-7:
        from ..core.kinematics2d.native_collision_3d import _evaluate_common_volume
        volume,_,result = _evaluate_common_volume(part,tool,include_bbox=True,include_shape=True)
        if volume > threshold:
            common = result
    if common is not None:
        gap,points = 0.,()
    elif overlap_only:
        return None
    elif decision_refine and known_minimum and volume==0.:
        # The full native overlap test above was retained. A previously
        # measured physical pair proves the distance cannot exceed the
        # interval radius, and a zero retained witness cannot improve.
        return _REFINE_NO_WITNESS
    elif volume > 0 and known_minimum:
        # The existing exact-volume rule forces this subthreshold penetration
        # to gap zero. An already-retained zero/penetrating witness cannot be
        # improved, so do not compute and discard another nearest point.
        gap,points = 0.,()
    else:
        gap,pairs,_ = (distance_index.distance(part,tool,source=source_shape,
                                 known_disjoint=known_minimum and volume==0 and source_shape is not None) if distance_index is not None
                       else part.distToShape(tool))
        if not pairs or not isfinite(gap) or gap < 0:
            raise ValueError("Invalid OCC distance")
        gap = 0. if volume > 0 else gap
        points = tuple(tuple(p) for p in pairs[0])
    return Witness(phase,t,name,kind,gap,points,common,part,tool,angle)


def severity(row):
    return (row.common is not None, row.common.Volume if row.common is not None else -row.gap)


def record(best,row):
    old = best.get(row.obstacle)
    if old is None or severity(row)>severity(old):
        best[row.obstacle]=row


def measure(frame, phase, fraction, best, pulse, ordered, angle=None):
    closest = float("inf")
    if not frame.sheet or not frame.tools:
        raise ValueError("Missing sheet or obstacle geometry")
    for (tool_id,tool),ranked in zip(frame.tools,ordered(frame)):
        limit = best[tool_id].gap if tool_id in best else float("inf")
        for bound,idx in ranked:
            panel_id,part = frame.sheet[idx]
            pulse()
            if bound > max(limit,2.):
                closest = min(closest,bound)
                break
            row = probe(part,tool,phase,fraction,panel_id,tool_id,angle=angle)
            closest = min(closest,row.gap)
            record(best,row)
            limit = best[tool_id].gap
    return closest


def _placed(shape, pose):
    placed = shape.copy()
    placed.Placement = pose.multiply(shape.Placement)
    return placed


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
        landed = {key:_placed(shape,delta) for key,shape in start.sheet}
        for key,shape in end.sheet:
            if key not in landed or (landed[key].CenterOfMass-shape.CenterOfMass).Length>0.02:
                raise ValueError("Inconsistent transition geometry · "+key)
            if (abs(shape.Volume-landed[key].Volume)>max(1e-5,1e-7*shape.Volume) or
                    any(abs(a-b)>.02 for a,b in zip(_bounds_tuple(shape),_bounds_tuple(landed[key])))):
                raise ValueError("Inconsistent transition solid · "+key)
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
    result = Passage()
    for _ in traverse(start,end,lift,result):
        pulse()
    return result.count,result.rows


@dataclass
class Passage:
    count: int = 0
    unresolved: int = 0
    rows: tuple = ()


def traverse(start,end,lift,result,*,initial=False,resolution=.02,threshold=1e-7,nearest=False,on_overlap=None,reference=False):
    """Bound each remaining rigid pair over an interval from its midpoint.

    At fixed orientation an axis sweep also rejects supports moving apart.
    A resolution or depth limit without a proof leaves an open interval.
    """
    import FreeCAD as A
    from ..core.kinematics2d.trajectory_sampling import separation
    if not isfinite(lift) or lift<0 or not isfinite(resolution) or resolution<=0:
        raise ValueError("Invalid transfer")
    if not start.sheet or not start.tools or (end and (not end.sheet or not end.tools)):
        raise ValueError("Missing sheet or obstacle geometry")
    box = _bounds(start.sheet)
    center = box.Center
    initial_bounds = tuple(_bounds_tuple(s) for _,s in start.sheet)
    from ..core.kinematics2d.rigid_clearance import RigidPairs
    proofs = None if reference else RigidPairs()
    distances = {}
    from ..core.kinematics2d.native_distance_index import NativeDistanceIndex
    distance_index = NativeDistanceIndex() if not reference else None
    upper_bounds = TranslationUpperBounds() if not reference and nearest else None
    path = list(legs(start,end,lift))
    if initial:
        path = [(phase,b,a,r1,r0,tools) for phase,(_,a,b,r0,r1,tools)
                in zip(("IN","SET"),reversed(path[:2]))]
    for phase,a,b,r0,r1,obstacles in path:
        finished = result.rows
        best = {}
        # A scalar lower bound can certify the whole interval. Do not
        # pay for a CAD distance for every remote component at each pose.
        def promising(i,j):
            return separation(initial_bounds[i],boxes[j])
        angle = (r1*r0.inverted()).Angle
        angle = min(angle,2*pi-angle)
        delta = b-a
        if not isfinite(angle+delta.Length):
            raise ValueError("Invalid transfer motion")
        boxes = tuple(_bounds_tuple(s) for _,s in obstacles)
        candidates = tuple(sorted(((i,j) for i in range(len(start.sheet)) for j in range(len(boxes))),
                                  key=lambda ij:promising(*ij)))
        stack = [(0.,1.,candidates,0)]
        # Both endpoints matter even if a midpoint can bound the motion.
        for endpoint_t in (0.,1.):
            stack.append((endpoint_t,endpoint_t,candidates,0))
        blocked = set()
        while stack:
            yield None
            left,right,pairs,depth = stack.pop()
            t = (left+right)*.5
            half = (right-left)*.5
            pos = a+delta*t
            rot = r0.slerp(r1,t) if angle>0 else r0
            pose = A.Placement(pos-rot.multVec(center),rot)
            result.count += 1
            matrix = pose.toMatrix()
            orientation = tuple(tuple(getattr(matrix,f"A{i}{j}") for j in (1,2,3)) for i in (1,2,3))
            relative = PlacementTransform3D(orientation,tuple(pose.Base))
            # A refined interval often has only one pair left. Do not copy
            # every unrelated folded zone into each child interval.
            moved = {}
            radius = delta.Length*half + box.DiagonalLength*sin(angle*half*.5)
            pending = []
            for i,j in pairs:
                if (i,j) in blocked:
                    continue
                panel,source = start.sheet[i]
                if i not in moved:
                    part = _placed(source,pose)
                    moved[i] = part,_bounds_tuple(part)
                part,bbox = moved[i]
                kind,tool = obstacles[j]
                lower = separation(bbox,boxes[j])
                old = best.get("" if nearest else kind)
                # Refine measured minima only at poses actually visited.
                if lower > 1e-7 and old and lower>=old.gap:
                    if lower>radius+1e-7 or (not angle and any(
                            bbox[k+3]+abs(delta[k])*half < boxes[j][k]-1e-7
                            or bbox[k]-abs(delta[k])*half > boxes[j][k+3]+1e-7 for k in range(3))):
                        continue
                    if radius>resolution and depth<24:
                        pending.append((i,j))
                        continue
                yield None
                # Interiors still need a distance to bound relative travel.
                only_overlap = radius==0 and old is not None and old.gap==0
                # Adjacent legs share endpoints. Only an exact relative pose
                # of the same two immutable source objects may share a gap.
                key = (i,id(tool),relative)
                if not reference and key in distances:
                    gap,points = distances[key]
                    row = Witness(phase,t,panel,kind,gap,points,None,part,tool)
                else:
                    # Do not replace the adaptive schedule with SAT. Skip
                    # only when the exact probe would definitely terminate
                    # this interval AND could not improve a displayed gap.
                    if (proofs and old and lower<=1e-7 and
                            proofs.excludes(source,tool,relative,max(old.gap,radius+1e-7))):
                        continue
                    row = probe(part,tool,phase,t,panel,kind,threshold,
                                overlap_only=not reference and only_overlap,
                                distance_index=distance_index,
                                known_minimum=not reference and old is not None and old.gap==0.,
                                source_shape=source if half else None,
                                decision_refine=(upper_bounds is not None and not angle and half>0
                                    and old is not None and old.gap==0.
                                    and upper_bounds.forces_refinement(source,tool,relative,radius)))
                    if row is None:
                        continue
                    if row is not _REFINE_NO_WITNESS:
                        if not reference and not half and row.common is None and row.points and len(distances)<512:
                            distances[key] = row.gap,row.points
                        if upper_bounds is not None and not angle and row.common is None and row.points:
                            upper_bounds.remember(source,tool,relative,row.points)
                # A decision-only bound cannot affect numeric observations,
                # contact records, or blocked pairs; only retain refinement.
                if row is not _REFINE_NO_WITNESS:
                    if not nearest:
                        record(best,row)
                    elif old is None or severity(row)>severity(old):
                        best[""] = row
                    if row.common is not None:
                        if on_overlap is not None:
                            on_overlap(row)
                        blocked.add((i,j))
                        result.rows = finished+tuple(best.values())
                        continue
                if not half or (row is not _REFINE_NO_WITNESS and row.gap>radius+1e-7) or radius==0:
                    continue
                if not angle and any(
                        bbox[k+3]+abs(delta[k])*half <= boxes[j][k]
                        or bbox[k]-abs(delta[k])*half >= boxes[j][k+3] for k in range(3)):
                    continue
                if radius<=resolution or depth>=24:
                    result.unresolved += 1
                else:
                    pending.append((i,j))
            if pending:
                stack.append((t,right,pending,depth+1))
                stack.append((left,t,pending,depth+1))
        result.rows = finished+tuple(best.values())
