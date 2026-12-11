"""Station sampled volumetric supplement; same machine datums as Coin.

Mesh crossing misses containment and coplanar contacts. For pairs not
already tested by Mesh, compare exact sampled component bounds then common
volume. Clamps are nominal configured boxes; machine frame and gauge use
the registered native CAD when available. No continuous safety proof.
"""
from math import isfinite\n\nfrom .native_collision_3d import compute_aabb_gap, _evaluate_common_volume
from .mesh_sequence_screen import _is_forming_contact_sliver, MeshBudgetExpired
from .press_cycle import CyclePhase


def volume_candidates(components, objects, *, phase, fraction, active_station,
                      active_bend, min_overlap, skip, check_budget,
                      gap=compute_aabb_gap, common=_evaluate_common_volume):
    """Yield hit/unresolved/sliver tuples for sampled CAD component pairs."""
    for sid,kind,tool in objects:
        check_budget()
        for component,sheet in components:
            check_budget()
            pair=(sid,kind,component,phase is CyclePhase.TRANSFER)
            if pair in skip:
                continue
            try:
                distance=gap(sheet.BoundBox,tool.BoundBox)
                if distance is None:
                    raise ValueError("Missing native bounding box")
                if distance>1e-7:
                    continue
                volume,bounds=common(sheet,tool,include_bbox=True)
                check_budget()
                if volume<=min_overlap:
                    continue
                verdict=("sliver" if sid==active_station and _is_forming_contact_sliver(
                    kind,phase,component,active_bend,volume,bounds,fraction=fraction)
                    else "hit")
                yield verdict,pair,dict(occ_overlap_volume_mm3=volume,overlap_bbox_xyz_mm=bounds)
            except MeshBudgetExpired:
                raise
            except Exception as exc:
                yield "unresolved",pair,dict(reason=str(exc))



def transform_components_for_scene(named_components, placement, objects, transform,
                                   check_budget, *, gap=compute_aabb_gap,
                                   tolerance=1e-7):
    """Apply a conservative component-envelope screen before OCC transforms.

    The component's local BRep AABB is transformed by its eight corners into
    machine XYZ. A component is transformed only if that enclosing box may
    overlap at least one machine object. Invalid/missing proxy data falls back
    to transforming the component; it can never be silently discarded.

    This is a broad-phase optimization only. Every retained component still
    goes through the normal native BRep AABB/Common path in volume_candidates.
    """
    from .component_collision_oracle import _machine_box

    source = tuple(named_components)
    targets = tuple(objects)
    if not source:
        return (), {"components": 0, "aabb_rejected": 0,
                    "transformed": 0, "proxy_fallbacks": 0}
    target_boxes = []
    proxy_fallbacks = 0
    for _sid, _kind, target in targets:
        check_budget()
        try:
            if target is None or target.isNull():
                raise ValueError("invalid_machine_object")
            box = target.BoundBox
            # Validate the target box through the same gap primitive used by
            # the exact broad phase. None means its bounds cannot be trusted.
            if not all(hasattr(box, name) for name in (
                    "XMin", "XMax", "YMin", "YMax", "ZMin", "ZMax")):
                raise ValueError("missing_machine_object_bounds")
            target_boxes.append(box)
        except MeshBudgetExpired:
            raise
        except Exception:
            proxy_fallbacks += 1
            target_boxes = []
            break

    selected = []
    rejected = 0
    for component_id, shape in source:
        check_budget()
        keep = not target_boxes
        if target_boxes:
            try:
                if shape is None or shape.isNull():
                    raise ValueError("invalid_component_shape")
                machine_box = _machine_box(shape.BoundBox, placement)
                for target_box in target_boxes:
                    check_budget()
                    distance = gap(machine_box, target_box)
                    if (distance is None or not isfinite(float(distance))
                            or float(distance) < 0):
                        raise ValueError("unreadable_machine_gap")
                    if float(distance) <= tolerance:
                        keep = True
                        break
            except MeshBudgetExpired:
                raise
            except Exception:
                # A proxy failure is not clearance evidence.
                keep = True
                proxy_fallbacks += 1
        if keep:
            selected.append((component_id, transform(shape)))
        else:
            rejected += 1
    return tuple(selected), {
        "components": len(source),
        "aabb_rejected": rejected,
        "transformed": len(selected),
        "proxy_fallbacks": proxy_fallbacks,
    }


class StationSceneSampler:
    def __init__(self, session, setup, meshes, clamps, library_root, gauge_model, check_budget, trace):
        import FreeCAD as App
        import Part
        from freecad.bendseq.ui.coin3d_machine import load_frame_native_shapes, load_gauge_native_shape, load_gauge_envelope
        from .tooling_assembly import clamp_spans_for_centres
        self.App=App
        self.session=session
        self.setup=setup
        self.meshes=meshes
        self.gauge_model=gauge_model
        self.trace=trace
        self.prisms={}
        self.zones={}
        self.folded_key=None
        self.folded=()
        self.reported=set()
        self.unchecked=["CONTINUOUS_MOTION","SIMULTANEOUS_GROUPED_FORMING","TOOL_TOOL_CONTACT","DYNAMIC_BACKGAUGE_MOTION"]
        self.punch_top=next(tool.machine_shape.BoundBox.ZMax for _,kind,tool,_ in meshes if kind=="punch")
        self.bed_z=next(tool.machine_shape.BoundBox.ZMin for _,kind,tool,_ in meshes if kind=="die")
        self.fixed=()
        self.beam=None
        self.gauge=None
        self.clamps=[]
        for i,(lo,hi) in enumerate(clamp_spans_for_centres(clamps.centres_mm,clamps.width_mm)):
            check_budget()
            shape=Part.makeBox(hi-lo,clamps.depth_mm,clamps.height_mm,
                App.Vector(lo,-clamps.depth_mm/2,self.punch_top))
            self.clamps.append((f"CLAMP-{i+1}","clamp",shape))
        if not self.clamps:
            self.unchecked.append("CLAMPS_NOT_CONFIGURED")
        self.beam_offset=self.punch_top+clamps.height_mm
        check_budget()
        try:
            frame,beam=load_frame_native_shapes(library_root)
            self.fixed=tuple((f"FRAME-{i+1}","frame",self.moved(shape,0,0,self.bed_z))
                             for i,shape in enumerate(frame))
            self.beam=beam
        except Exception as exc:
            self.unchecked.append("MACHINE_BODY_CAD_UNAVAILABLE")
            trace("SCENE_COMPONENT_UNAVAILABLE",component="frame",error=str(exc))
        check_budget()
        if gauge_model is not None and gauge_model.cad_geometry_enabled:
            try:
                self.gauge=load_gauge_native_shape(library_root)
                self.gauge_bounds,self.gauge_face_span=load_gauge_envelope(library_root)
            except Exception as exc:
                self.unchecked.append("STATIC_BACKGAUGE_CAD_UNAVAILABLE")
                trace("SCENE_COMPONENT_UNAVAILABLE",component="backgauge",error=str(exc))
        else:
            self.unchecked.append("BACKGAUGE_NOT_CONFIGURED")
        check_budget()
        trace("SCENE_READY",clamps=len(self.clamps),frame_bodies=len(self.fixed),
              beam=self.beam is not None,gauge=self.gauge is not None,unchecked=self.unchecked)

    def moved(self,shape,x,y,z):
        result=shape.copy()
        result.translate(self.App.Vector(x,y,z))
        return result

    def sample(self,cycle,placement,operation,active_station,phase,fraction,min_overlap,
               skip,check_budget):
        from .native_bend_solid_3d import build_multi_bend_sheet_components,_apply_rigid_transform
        from .native_tool_loader import set_punch_ram_z
        from .preview_mesh_3d import build_sheet_preview_faces
        from .station_backgauge import resolve_station_backgauge,die_envelopes_for_gauge
        state=cycle.sequence.fold_state
        key=tuple(sorted(state.angles.items()))
        check_budget()
        if key!=self.folded_key:
            built=build_multi_bend_sheet_components(state,self.session.panel_build,
                panel_prism_cache=self.prisms,zone_shape_cache=self.zones)
            self.folded=tuple((name.removeprefix("bend_zone:"),shape) for name,shape in built.named_shapes())
            self.folded_key=key
        raw_components=self.folded
        ram=cycle.ram_z_mm
        objects=list(self.fixed)
        if self.beam is not None:
            objects.append(("BEAM","beam",self.moved(self.beam,0,0,ram+self.beam_offset)))
        for sid,kind,shape in self.clamps:
            check_budget()
            objects.append((sid,kind,self.moved(shape,0,0,ram)))
        for sid,kind,tool,_ in self.meshes:
            check_budget()
            shape=set_punch_ram_z(tool,ram).machine_shape if kind=="punch" else tool.machine_shape
            objects.append((sid,kind,shape))
        result={"findings":[],"unresolved":[],"slivers":[]}
        base=dict(operation=operation,bend=cycle.active_bend_id,active_station=active_station,
                  phase=phase.value,fraction=fraction,angle_deg=cycle.current_angle_deg,ram_z_mm=ram,
                  sampled_machine_pose=dict(angles_deg=dict(state.angles),rotation=placement.rotation,
                                            translation=placement.translation),
                  evidence="SAMPLED_NATIVE_COMPONENT_COMMON")
        if self.gauge is not None and phase is CyclePhase.APPROACH:
            try:
                if (not self.gauge_model.automatic and self.gauge_model.part_label
                        and self.gauge_model.part_label!=self.session.part_label):
                    raise ValueError("Manual gauge target belongs to another part")
                faces=build_sheet_preview_faces(state,self.session.panel_vertices_xy,cycle.active_bend_id,None,
                    machine_placement=placement,panel_meshes=getattr(self.session.unfold_data,"panel_meshes",None))
                target=resolve_station_backgauge(self.gauge_model,cycle.active_bend_id,faces,self.setup.machine_x_mm,
                    gauge_bounds=self.gauge_bounds,face_z_span=self.gauge_face_span,
                    die_obstacles=die_envelopes_for_gauge(self.meshes))
                if target.contact is None:
                    raise ValueError(target.reason or "Static gauge contact unresolved")
                s,z=target.contact
                for i,x in enumerate(target.stations):
                    objects.append((f"GAUGE-{i+1}","gauge",self.moved(self.gauge,x,-s,z)))
                self.trace("GAUGE_STATIC",operation=operation,stations=target.stations,contact=target.contact)
            except MeshBudgetExpired:
                raise
            except Exception as exc:
                result["unresolved"].append(dict(base,tool="gauge",station="GAUGE",component="contact",reason=str(exc)))
        components,proxy_stats=transform_components_for_scene(
            raw_components,placement,objects,
            lambda shape:_apply_rigid_transform(shape,placement,self.App),
            check_budget,
        )
        self.trace("COMPONENT_ENVELOPE_SCREEN",operation=operation,**proxy_stats)
        skip=set(skip)|{pair for op,pair in self.reported if op==operation}
        for verdict,pair,data in volume_candidates(components,objects,phase=phase,fraction=fraction,
                active_station=active_station,active_bend=cycle.active_bend_id,min_overlap=min_overlap,
                skip=skip,check_budget=check_budget):
            sid,kind,component,_=pair
            hit=dict(base,station=sid,tool=kind,component=component,
                     neighboring_station=kind in ("punch","die") and sid!=active_station,**data)
            if verdict=="hit":
                result["findings"].append(hit)
                self.reported.add((operation,pair))
                self.trace("NATIVE_COLLISION",hit=hit)
            elif verdict=="sliver":
                result["slivers"].append(hit)
            else:
                result["unresolved"].append(hit)
                self.trace("NATIVE_CONFIRMATION_ERROR",hit=hit)
        return result
