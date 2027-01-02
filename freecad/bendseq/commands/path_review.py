"""Owner-thread trajectory checks. Keep bounded witnesses outside B-Code."""
from dataclasses import dataclass,field
from pathlib import Path
from ..core.kinematics2d.trajectory_sampling import separation, transformed_bounds
from .transfer_review import (_bounds_tuple, _frame, Passage, probe, severity, traverse)


@dataclass
class Result:
    mode: str
    samples: int = 0
    open_intervals: int = 0
    reference: bool = field(default=False,kw_only=True)
    warnings: list = field(default_factory=list)
    witnesses: dict = field(default_factory=dict)
    # Extended mode needs one exact blocking witness per pair/phase, not
    # another expensive BRep common at every position after confirmation.
    # Diagnostic mode retains its higher-density observations.
    blocked_pairs: set = field(default_factory=set,repr=False)

    # Keep one numeric result per colliding pair independently of the
    # limited number of full BRep witnesses retained for the viewer.
    contacts: dict = field(default_factory=dict,repr=False)

    def record_contact(self,row,phase=None):
        phase = phase or row.phase
        key = phase,row.panel,row.obstacle
        volume = row.common.Volume
        if key not in self.contacts or volume>self.contacts[key]["overlap_mm3"]:
            self.contacts[key] = dict(phase=phase,fraction=row.fraction,angle_deg=row.angle,
                                      panel=row.panel,obstacle=row.obstacle,overlap_mm3=volume)

    def add(self,row):
        if row.common is not None:
            self.record_contact(row)
        # One worst observation per phase and obstacle in diagnostics,
        # otherwise one per phase. Never keep a history of all CAD poses.
        key = (row.phase,row.obstacle if self.mode=="diagnostic" else "")
        old = self.witnesses.get(key)
        if old is None or severity(row)>severity(old):
            self.witnesses[key]=row

    @property
    def worst(self):
        return max(self.witnesses.values(),key=severity,default=None)

    @property
    def hit(self):
        return self.worst is not None and self.worst.common is not None

    def numeric(self):
        """Diagnostics contain values only. Native shapes stay in the viewer."""
        return dict(mode=self.mode,samples=self.samples,open_intervals=self.open_intervals,
                    warnings=list(self.warnings),contacts=list(self.contacts.values()),observations=[
                        dict(phase=r.phase,fraction=r.fraction,angle_deg=r.angle,panel=r.panel,
                             obstacle=r.obstacle,gap_mm=r.gap,
                             overlap_mm3=r.common.Volume if r.common is not None else None)
                        for r in self.witnesses.values()])

    def summary(self):
        from ..ui.operation_editor import label
        row = self.worst
        parts = [label(self.mode.title()),str(self.samples)]
        if row:
            parts.extend((label(row.phase),label(row.obstacle),
                          f"{row.common.Volume:.4g} mm³" if self.hit else f"{row.gap:.3f} mm"))
            if row.angle is not None:
                parts.append(f"{row.angle:+.3f}°")
        if self.open_intervals:
            parts.extend((label("Open intervals"),str(self.open_intervals)))
        return " · ".join(parts+self.warnings)


def transfer(result,start,end,lift,threshold,initial=False):
    passage = Passage()
    def overlap(row):
        result.record_contact(row,"Initial loading / "+row.phase if initial else row.phase)
    try:
        for tick in traverse(start,end,lift,passage,initial=initial,threshold=threshold,
                             nearest=result.mode!="diagnostic",on_overlap=overlap,reference=result.reference,
                             resolution=.005 if result.mode=="diagnostic" else .02):
            yield tick
    finally:
        result.samples += passage.count
        result.open_intervals += passage.unresolved
        for row in passage.rows:
            if initial:
                row.phase = "Initial loading" + " / " + row.phase
            result.add(row)


def shifted(shape,x,y,z):
    import FreeCAD as A
    copy = shape.copy()
    copy.translate(A.Vector(x,y,z))
    return copy


def mounted_frame(root):
    """Same assembly, sign and datums as Coin, in machine XYZ = (depth,-S,Z)."""
    import json
    from ..ui.coin3d_machine import (_machine_document,_frame_bodies,_global_shape,
                                    _mount_origin,_moving_mount_face,resolve_machine_frame_fcstd)
    path = resolve_machine_frame_fcstd(root)
    if path is None:
        raise ValueError("machine_frame.FCStd")
    mount = json.loads(path.with_suffix(".tooling.json").read_text(encoding="utf-8"))["visual_mount"]
    sign = mount["operator_y_sign"]
    if sign not in (-1,1):
        raise ValueError("operator_y_sign")
    with _machine_document(path) as doc:
        bodies,ram = _frame_bodies(doc,mount)
        bed = doc.getObject(mount["bed_object"])
        if bed not in bodies or bed==ram:
            raise ValueError("Missing bed")
        shapes = {body.Name:_global_shape(body) for body in bodies}
        origin = _mount_origin(shapes[bed.Name],mount["bed_face"],1)
        top = _moving_mount_face(shapes[ram.Name],mount.get("moving_face","Face1")).CenterOfMass
        rows = []
        for name,shape in shapes.items():
            if not shape.Solids or not shape.isValid():
                raise ValueError(name)
            moving = name==ram.Name
            base = shifted(shape,-origin.x,-origin.y,-(top.z if moving else origin.z))
            if sign==-1:
                import FreeCAD as A
                base.rotate(A.Vector(),A.Vector(0,0,1),180.)
            rows.append(("ram" if moving else "frame:"+name,base))
        return tuple(rows)


def gauges(panel,index,setup):
    from ..ui.coin3d_machine import gauge_geometry_key
    from ..core.kinematics2d.backgauge_cad_3d import BackgaugeCAD3D
    stations,contact,note = panel._coin_backgauge_positions(index,at_collision=True,tooling=setup)
    if not stations or contact is None:
        raise ValueError(note or "Backgauge")
    filename = gauge_geometry_key(panel.tool_library.library_root)[0]
    adapter = BackgaugeCAD3D(library_dir=Path(filename).parent)
    shape, = adapter.preview_positioned_shapes(1.,0.)
    if not shape.isValid() or not shape.Solids:
        raise ValueError("Invalid gauge CAD")
    at = shape.Faces[adapter.stop_face_index-1].CenterOfMass
    s,z = contact
    return tuple(("gauge:"+str(i+1),shifted(shape,x-at.x,-s-at.y,z-at.z))
                 for i,x in enumerate(stations))


def closest(result,phase,t,angle,sheet,obstacles,threshold,*,self_check=False,overlap_only=False,
            relative_groups=None,invariant_clear=None,allowed=None,panel_separation=None,anchors=None,pose_for=None):
    """Check all overlapping boxes, plus candidates for sampled distance."""
    if not sheet or not obstacles:
        raise ValueError("Missing CAD")
    panels = [(name,part,_bounds_tuple(part)) for name,part in sheet]
    boxes = tuple(_bounds_tuple(s) for _,s in obstacles)
    order = range(len(boxes))
    if not self_check and not overlap_only:
        order = sorted(order,key=lambda j:min(separation(b,boxes[j]) for _,_,b in panels))
    for j in order:
        kind,tool = obstacles[j]
        box = boxes[j]
        candidates = panels[:j] if self_check else panels
        for gap,i in sorted((separation(b,box),i) for i,(_,_,b) in enumerate(candidates)):
            name,part,_ = candidates[i]
            if allowed is not None and (name,j) not in allowed:
                continue
            pair = (name,kind)
            hit_key = (phase,name,kind)
            if result.mode!="diagnostic" and hit_key in result.blocked_pairs:
                continue
            invariant = (self_check and relative_groups is not None
                         and invariant_clear is not None and name in relative_groups
                         and kind in relative_groups and relative_groups[name]==relative_groups[kind])
            if not result.reference and invariant and pair in invariant_clear:
                continue
            old = result.witnesses.get((phase,kind if result.mode=="diagnostic" else ""))
            if gap>1e-7:
                if self_check or overlap_only:
                    break
                if old and gap>=old.gap:
                    break
            yield None
            if self_check or overlap_only:
                if (self_check and not result.reference and panel_separation is not None
                        and panel_separation(name,kind)):
                    if invariant:
                        invariant_clear.add(pair)
                    continue
                from ..core.kinematics2d.native_collision_3d import _evaluate_common_volume
                from .transfer_review import Witness
                volume,_,common = _evaluate_common_volume(part,tool,include_bbox=True,include_shape=True)
                if volume>threshold:
                    result.add(Witness(phase,t,name,kind,0.,(),common,part,tool,angle))
                    if result.mode!="diagnostic":
                        result.blocked_pairs.add(hit_key)
                elif invariant:
                    invariant_clear.add(pair)
            else:
                anchor_key=(phase,name,kind)
                anchor_pose=pose_for(name,kind) if anchors is not None and pose_for is not None else None
                if anchors is not None and old is not None and anchors.excludes(anchor_key,anchor_pose,old.gap):
                    continue
                # A zero minimum cannot improve. Keep the full volume test
                # for penetration or enclosure, including diagnostic repeats.
                row = probe(part,tool,phase,t,name,kind,threshold,angle,
                            overlap_only=not result.reference and old is not None and old.gap==0)
                if row is None:
                    continue
                if anchors is not None:
                    anchors.remember(anchor_key,anchor_pose,row)
                result.add(row)
                if row.common is not None and result.mode!="diagnostic":
                    result.blocked_pairs.add(hit_key)


class PressReview:
    """Observe the cloned cycle before each mesh query, never seek the GUI."""
    def __init__(self,panel,mode,lift,threshold,*,reuse=None,reference=False):
        self.panel,self.mode,self.lift,self.threshold = panel,mode,lift,threshold
        self.results = {}
        self.reference = reference
        self.reuse = {} if reference else (reuse or {})
        self.negatives = {}
        self.finished_routes = set()
        self.frame = None
        self.last = self.previous = self.last_sheet = None
        self.zones = {}
        self.forming_proof_stats = {}
        self.self_proof_stats = {}
        self.forming_proofs = None
        self.distance_anchors = None
        self.forming_projection_enabled = not reference

    def disable_forming_projection(self):
        # An unknown callback can retain or mutate a positioned CAD solid.
        # Never infer separation from its original immutable source in that run.
        self.forming_projection_enabled = False
        self.forming_proofs = None
        self.distance_anchors = None

    def static_gauges(self,index,setup):
        return gauges(self.panel,index,setup)

    def begin(self,index,key,setup,tools):
        from ..ui.operation_editor import label
        result = self.results[key] = Result(self.mode,reference=self.reference)
        self.last = self.last_sheet = None
        self.self_clear = set()
        self.self_groups = None
        from ..core.kinematics2d.rigid_clearance import FormingPanelProofs
        self.forming_proofs = FormingPanelProofs() if self.forming_projection_enabled else None
        from ..core.kinematics2d.native_distance_anchor import DistanceAnchors
        self.distance_anchors = DistanceAnchors() if self.forming_projection_enabled and self.mode=="extended" else None
        self.fixed = ()
        self.ram = None
        if "clamps" not in tools:
            result.warnings.append("clamps")
        try:
            if self.frame is None:
                self.frame = mounted_frame(Path(self.panel.tool_library.library_root))
            bed = min(z for _,z in setup.die_polygons_machine()[0])
            self.top = (max(z for _,z in setup.punch_polygons_machine()[0])-setup.ram_z_mm
                        +self.panel._virtual_clamps().height_mm)
            self.fixed = tuple((name,shifted(shape,0,0,bed)) for name,shape in self.frame if name!="ram")
            self.ram = dict(self.frame)["ram"]
        except Exception as exc:
            result.warnings.append(label("Frame")+" · "+str(exc))
        try:
            self.fixed += self.static_gauges(index,setup)
        except Exception as exc:
            result.warnings.append(label("Backgauge")+" · "+str(exc))

    def proves_forming_separation(self,key,state,placement,component,prisms,kind,tool,ram_z):
        """Detached numerical proof; never skip the sample or its evidence.

        Only this observer builds the corresponding transformed source prisms.
        Preserve the exact confirmation path in reference mode.
        """
        if self.forming_proofs is None or component not in self.shapes:
            return False
        excluded = self.forming_proofs.excludes(state,placement,component,prisms,kind,tool,ram_z)
        pairs = self.forming_proofs.pairs
        self.forming_proof_stats[key] = pairs.tested,pairs.skipped,pairs.hits
        return excluded

    def restores_without_geometry(self,index,key):
        """An exact cycle and both route dependencies need no endpoint CAD.

        The preceding route may still be awaiting this operation's approach.
        In that case even a valid outgoing route needs its native endpoint.
        """
        saved = self.reuse.get(key)
        return bool(saved and saved[1] and self.previous is None
                    and (not index or index-1 in self.finished_routes))

    def restore(self,index,key,cycle,setup,tools,check,prisms):
        """Rebuild live endpoints only for links whose inputs have changed."""
        from .review_cache import replay_cycle
        from ..core.kinematics2d.press_cycle import CyclePhase
        saved,route_valid = self.reuse[key]
        if not self.restores_without_geometry(index,key):
            cycle.phase = CyclePhase.APPROACH
            cycle.ram_z_mm = cycle.upper_z_mm
            yield from self(index,key,cycle,cycle.current_workpiece_placement_3d(),setup,
                            tools,0.,check,prisms,endpoint_only=True)
        cycle.sequence.fold_state.set_angle(cycle.active_bend_id,cycle.target_angle_deg)
        cycle.phase = CyclePhase.RETRACT
        cycle.ram_z_mm = cycle.bottom_z_mm+(cycle.upper_z_mm-cycle.bottom_z_mm)
        if route_valid:
            # Preserve a missing neighbour / missing CAD warning detected now.
            current = self.results.get(key)
            if current and current.warnings:
                from dataclasses import replace
                self.results[key] = replace(saved.path,warnings=list(current.warnings))
            else:
                self.results[key] = saved.path
            self.finished_routes.add(index)
            self.previous = None
        else:
            replay_cycle(self.results[key],saved)
            yield from self(index,key,cycle,cycle.current_workpiece_placement_3d(),setup,
                            tools,1.,check,prisms,endpoint_only=True)
        self.negatives[key] = saved.negatives

    def __call__(self,index,key,cycle,placement,setup,tools,fraction,check,prisms,*,endpoint_only=False):
        import FreeCAD as A
        from ..core.kinematics2d.native_bend_solid_3d import build_multi_bend_sheet_components,_apply_rigid_transform
        from ..core.kinematics2d.native_tool_loader import set_punch_ram_z
        from ..ui.operation_editor import label
        if key not in self.results:
            self.begin(index,key,setup,tools)
        result = self.results[key]
        state = cycle.sequence.fold_state
        angle = cycle.current_angle_deg
        phase = cycle.phase.value
        z = cycle.ram_z_mm
        stamp = angle,placement
        changed = stamp!=self.last
        if changed:
            parts = build_multi_bend_sheet_components(state,self.panel.session.panel_build,
                        panel_prism_cache=prisms,zone_shape_cache=self.zones,active_bend_id=cycle.active_bend_id)
            self.last_sheet = tuple((k,_apply_rigid_transform(s,placement,A)) for k,s in parts.named_shapes())
            self.last = stamp
        sheet = self.last_sheet
        machine = tuple((k,(tool if k=="die" else set_punch_ram_z(tool,z)).machine_shape)
                        for k,(tool,_) in tools.items())
        extra = self.fixed
        if self.ram is not None:
            extra += (("ram",shifted(self.ram,0,0,self.top+z)),)
        if not endpoint_only:
            result.samples += 1
        if (phase=="APPROACH" and fraction==0.) or (phase=="RETRACT" and fraction==1.):
            frame = _frame(sheet,machine+extra,state,placement,self.panel.session.fixed_panel)
            if phase=="APPROACH":
                try:
                    if index==0:
                        yield from transfer(result,frame,None,self.lift,self.threshold,True)
                    elif self.previous and self.previous[0]==index-1:
                        _,prev,prior,previous_setup = self.previous
                        yield from transfer(prev,prior,frame,self.lift,self.threshold)
                        yield from gauge_path(self.panel,index-1,previous_setup,setup,prior,frame,prev,self.threshold)
                        prev.warnings.remove(label("Transfer path incomplete"))
                    elif index-1 not in self.finished_routes:
                        result.warnings.append(label("Transfer path incomplete"))
                except (ValueError,RuntimeError,TypeError,AttributeError,KeyError,IndexError,OSError) as exc:
                    result.warnings.append(label("Transfer path incomplete")+" · "+str(exc))
                self.previous = None
            else:
                self.previous = index,result,frame,setup
                if index+1==len(cycle.sequence.operation_steps):
                    yield from transfer(result,frame,None,self.lift,self.threshold)
                else:
                    # Remain incomplete on cancellation or a missing next setup.
                    result.warnings.append(label("Transfer path incomplete"))
        check()
        if endpoint_only:
            return
        if extra:
            # Stationary obstacles have the same relative transform until
            # the sheet moves. Start a fresh minimum at each phase boundary.
            active = extra if changed or not fraction else tuple(r for r in extra if r[0]=="ram")
            if active:
                fixed=dict(self.fixed)
                def pose_for(name,kind):
                    return self.distance_anchors.pose(state,placement,name,kind,prisms,self.zones,
                         cycle.active_bend_id,fixed,self.ram,self.top+z if self.ram is not None else 0.)
                yield from closest(result,phase,fraction,angle,sheet,active,self.threshold,
                                   anchors=self.distance_anchors,pose_for=pose_for)
        fingers = tuple(r for r in extra if r[0].startswith("gauge:"))
        if fingers:
            # Finger/die relative geometry never changes inside this operation.
            # Evaluate it once per phase, not at every intermediate ram height.
            finger_tools = machine if not fraction else tuple(r for r in machine if r[0]!="die")
            if finger_tools:
                yield from closest(result,phase,fraction,angle,fingers,finger_tools,self.threshold,overlap_only=True)
        if changed:
            if self.self_groups is None:
                active = state.bends[cycle.active_bend_id]
                moving = set(active.moving_subtree)
                self.self_groups = {name:int(name in moving) for name in state.transforms}
                self.self_groups.update(("bend_zone:"+b.bend_id,self.self_groups[b.fixed_panel])
                                        for b in state.ordered_bends if b.bend_id!=active.bend_id)
            # All non-active zones and panels in one rooted subtree remain
            # rigidly attached. A clear exact volume test in that subtree
            # therefore remains valid until the operation changes.
            def separates(left,right):
                excluded = self.forming_proofs.excludes_self(state,placement,left,right,prisms)
                pairs = self.forming_proofs.self_pairs
                self.self_proof_stats[key] = pairs.tested,pairs.skipped,pairs.hits
                return excluded
            yield from closest(result,phase,fraction,angle,sheet,sheet,self.threshold,self_check=True,
                               relative_groups=self.self_groups,invariant_clear=self.self_clear,
                               panel_separation=separates if self.forming_proofs is not None else None)
        # Mesh crossings alone miss containment. Feed *all* native box
        # overlaps to the normal CNC evaluator with its end-zone rules.
        self.candidates = []
        self.shapes = {k.split(":",1)[-1]:s for k,s in sheet}
        self.sheet_bounds = {name:_bounds_tuple(shape) for name,shape in self.shapes.items()}
        self.obstacle_bounds = {name:_bounds_tuple(shape) for name,shape in machine+extra}
        for kind,_ in machine:
            box = self.obstacle_bounds[kind]
            for name,bounds in self.sheet_bounds.items():
                if separation(box,bounds)<=1e-7:
                    self.candidates.append((kind,name))


def fold_passage(panel,index,result,lift):
    from .transfer_review import endpoint
    if index==0:
        yield from transfer(result,endpoint(panel,0,False),None,lift,1e-4,True)
    start = endpoint(panel,index,True)
    following = index+1<len(panel.session.controller.operation_steps)
    end = endpoint(panel,index+1,False) if following else None
    yield from transfer(result,start,end,lift,1e-4)


def fold_review(panel,indices,reports,lift,cancelled,deadline):
    from time import monotonic
    from dataclasses import replace
    from ..folding_brake.validation import Finding
    from ..ui.operation_editor import label
    steps = panel.session.controller.operation_steps
    for i in indices:
        key = steps[i].operation_id
        old = reports.get(key)
        if not old or old.status not in ("SAMPLED_CLEAR","UNVERIFIED") or not old.poses:
            continue
        result = old.trajectory
        if result is None:
            continue
        status = old.status
        findings = old.findings
        flow = fold_passage(panel,i,result,lift)
        try:
            while True:
                if cancelled() or monotonic()>=deadline:
                    status = "CANCELLED" if cancelled() else "TIME_LIMIT"
                    break
                if next(flow,False) is False:
                    if cancelled() or monotonic()>=deadline:
                        status = "CANCELLED" if cancelled() else "TIME_LIMIT"
                    break
        except (ValueError,RuntimeError,KeyError,AttributeError,TypeError,IndexError) as exc:
            result.warnings.append(label("Transfer path incomplete")+" · "+str(exc))
        finally:
            flow.close()
        if result.hit:
            status = "COLLISION"
            findings += (Finding("COLLISION",component=result.summary()),)
        elif status=="SAMPLED_CLEAR" and (result.open_intervals or result.warnings):
            status = "UNVERIFIED"
            findings += (Finding("GEOMETRY_UNVERIFIED",component=result.summary()),)
        reports[key] = replace(old,status=status,findings=findings)


def gauge_path(panel,index,setup,following,prior,current,result,threshold):
    """Simulated CNC transfer. Sweep each finger in the station's frame.

    Use the same three gauge legs and motion limits as the viewer. During
    animated transfers, also evaluate the controller's simultaneous SLERP.
    The withdrawal route remains a separate operator scenario.
    """
    from math import ceil,dist
    from ..core.kinematics2d.gauge_motion_limits import gauge_transfer
    from ..core.kinematics2d.workpiece_transfer_3d import build_transfer_3d
    from ..core.kinematics2d.native_bend_solid_3d import _apply_rigid_transform
    from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
    from ..ui.operation_editor import label
    import FreeCAD as A
    from ..core.kinematics2d.rigid_clearance import RigidPairs
    proofs = RigidPairs() if not getattr(result,"reference",False) else None
    motion = None
    if getattr(getattr(panel,"press_cycle",None),"animate_workpiece_transfer",False):
        motion = build_transfer_3d(prior.anchor,current.anchor,max_linear_mm_s=1.,max_angular_deg_s=1.)
    tools = tuple(r for r in prior.tools if not r[0].startswith("gauge:"))
    fingers = tuple(r for r in prior.tools if r[0].startswith("gauge:"))
    target = tuple(r for r in current.tools if r[0].startswith("gauge:"))
    if not fingers or len(fingers)!=len(target):
        result.warnings.append(label("Gauge repositioning not checked"))
        fingers = ()
    if fingers:
        xs,a,_ = panel._coin_backgauge_positions(index,at_collision=True,tooling=setup)
        ys,b,_ = panel._coin_backgauge_positions(index+1,at_collision=True,tooling=following)
        bounds,span,outline,sections = panel._gauge_limit_geometry(index,setup)
        model = panel.backgauge_model
        def at(t):
            position = gauge_transfer(a,b,xs,ys,t,model.z_min_mm,model.z_max_mm,
                          gauge_bounds=bounds,face_z_span=span,die_polygon=outline,die_spans=sections)
            if position is None:
                raise ValueError(label("Gauge repositioning not checked"))
            s,z,stations = position
            if 0<t<1:
                pos,note = panel._limit_gauge_height(index,BackgaugePosition2D(s,z),z,
                                                      stations=stations,tooling=setup)
                if pos is None:
                    raise ValueError(note)
                s,z = pos.s_mm,pos.z_mm
            return tuple((x-x0,a[0]-s,z-a[1]) for x0,x in zip(xs,stations))
    else:
        def at(t):
            return ()
    if not motion and not fingers:
        return
    if motion:
        if not prior.sheet:
            raise ValueError("Missing sheet CAD")
        inverse = prior.anchor.inverse()
        sources = tuple((name,shape,_bounds_tuple(shape)) for name,shape in prior.sheet)
        fixed = tuple((kind,_bounds_tuple(shape)) for kind,shape in tools)
    scale = .5 if result.mode=="diagnostic" else 1.
    for left,right in ((0.,.2),(.2,.8),(.8,1.)):
        length = max((dist(u,v) for u,v in zip(at(left),at(right))),default=0.)
        n = max(1,ceil(length/(3.*scale)))
        if motion:
            n = max(n,ceil((right-left)*max(motion.angular_displacement_deg,
                                            motion.translation_distance_mm/3.)/scale))
        if n>10000:
            raise ValueError("Gauge trajectory subdivision limit")
        for i in range(n+1):
            yield None
            t = left+(right-left)*i/n
            xyz = at(t)
            moved = tuple((name,shifted(shape,*delta)) for (name,shape),delta in zip(fingers,xyz))
            result.samples += 1
            if moved:
                yield from closest(result,"Backgauge",t,None,moved,tools,threshold,overlap_only=True)
                yield from closest(result,"Backgauge",t,None,moved,moved,threshold,self_check=True)
            if motion:
                tf = inverse.then(motion.pose_at(t*motion.duration_s))
                candidates = tuple(zip(fixed,tools))+tuple(
                    ((kind,_bounds_tuple(shape)),finger) for (kind,shape),finger in zip(moved,fingers))
                if not candidates:
                    raise ValueError("Missing obstacle CAD")
                # Translate into the original finger frame. Keep the actual
                # moving CAD for all exact probes and viewer witnesses.
                allowed = set()
                sheet = []
                from dataclasses import replace
                relative = [tf]*len(tools)+[replace(tf,translation=tuple(
                    u-v for u,v in zip(tf.translation,delta))) for delta in xyz]
                for name,shape,source in sources:
                    box = transformed_bounds(source,tf)
                    possible = False
                    for j,((kind,other),(_,tool)) in enumerate(candidates):
                        if result.mode!="diagnostic" and ("TRANSFER",name,kind) in result.blocked_pairs:
                            continue
                        if separation(box,other)>1e-7:
                            continue
                        if proofs and proofs.excludes(shape,tool,relative[j]):
                            continue
                        allowed.add((name,j))
                        possible = True
                    if possible:
                        sheet.append((name,_apply_rigid_transform(shape,tf,A)))
                if sheet:
                    yield from closest(result,"TRANSFER",t,None,sheet,tools+moved,threshold,
                                       overlap_only=True,allowed=allowed)
    if proofs:
        result.projection_stats = (proofs.tested,proofs.skipped,proofs.hits)
