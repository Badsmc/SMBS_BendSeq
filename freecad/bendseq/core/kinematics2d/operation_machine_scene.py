"""Native press-frame collision supplement for per-operation FAST/Mesh checks.

Checks the formed workpiece against the registered fixed frame, moving beam,
configured clamps, and the active operation's real punch/die solids. This is
sampled evidence only; it does not certify continuous transfer motion.
"""
from .station_scene_collision import volume_candidates, transform_components_for_scene


class OperationMachineSceneSampler:
    def __init__(self, session, operation_tool_meshes, clamps, library_root,
                 check_budget, trace):
        import FreeCAD as App
        import Part
        from freecad.bendseq.ui.coin3d_machine import load_frame_native_shapes
        from .tooling_assembly import clamp_spans_for_centres

        self.App = App
        self.session = session
        self.operation_tool_meshes = operation_tool_meshes
        self.trace = trace
        self.prisms = {}
        self.zones = {}
        self.folded_key = None
        self.folded = ()
        self.reported = set()
        self.unchecked = ["CONTINUOUS_MOTION", "INTER_OPERATION_TRANSFER",
                          "BACKGAUGE_MOTION", "TOOL_TOOL_CONTACT"]
        punches = [tool for (operation, pair) in operation_tool_meshes.items()
                   for kind, (tool, _triangles) in pair.items() if kind == "punch"]
        dies = [tool for pair in operation_tool_meshes.values()
                for kind, (tool, _triangles) in pair.items() if kind == "die"]
        if not punches or not dies:
            raise ValueError("Per-operation machine scene requires real punch and die meshes")
        self.punch_top = max(float(tool.machine_shape.BoundBox.ZMax) for tool in punches)
        self.bed_z = min(float(tool.machine_shape.BoundBox.ZMin) for tool in dies)
        self.fixed = ()
        self.beam = None
        self.clamps = []
        for index, (lo, hi) in enumerate(clamp_spans_for_centres(
            clamps.centres_mm, clamps.width_mm
        )):
            check_budget()
            shape = Part.makeBox(
                hi - lo, clamps.depth_mm, clamps.height_mm,
                App.Vector(lo, -clamps.depth_mm / 2, self.punch_top),
            )
            self.clamps.append((f"CLAMP-{index + 1}", "clamp", shape))
        if not self.clamps:
            self.unchecked.append("CLAMPS_NOT_CONFIGURED")
        self.beam_offset = self.punch_top + clamps.height_mm
        check_budget()
        try:
            frame, beam = load_frame_native_shapes(library_root)
            self.fixed = tuple(
                (f"FRAME-{index + 1}", "frame", self._moved(shape, 0, 0, self.bed_z))
                for index, shape in enumerate(frame)
            )
            self.beam = beam
            if not self.fixed or self.beam is None:
                raise ValueError("Registered frame model has no fixed bodies or moving beam")
        except Exception as exc:
            self.unchecked.append("MACHINE_BODY_CAD_UNAVAILABLE")
            trace("SCENE_COMPONENT_UNAVAILABLE", component="machine_frame", error=str(exc))
        check_budget()
        trace("OPERATION_MACHINE_SCENE_READY", clamps=len(self.clamps),
              fixed_frame_bodies=len(self.fixed), moving_beam=self.beam is not None,
              unchecked=list(self.unchecked))

    def _moved(self, shape, x, y, z):
        result = shape.copy()
        result.translate(self.App.Vector(x, y, z))
        return result

    def sample(self, cycle, placement, operation, active_station, phase, fraction,
               min_overlap, skip, check_budget):
        from .native_bend_solid_3d import (
            build_multi_bend_sheet_components, _apply_rigid_transform,
        )
        from .native_tool_loader import set_punch_ram_z

        state = cycle.sequence.fold_state
        key = tuple(sorted(state.angles.items()))
        check_budget()
        if key != self.folded_key:
            built = build_multi_bend_sheet_components(
                state, self.session.panel_build,
                panel_prism_cache=self.prisms, zone_shape_cache=self.zones,
            )
            self.folded = tuple(
                (name.removeprefix("bend_zone:"), shape)
                for name, shape in built.named_shapes()
            )
            self.folded_key = key
        raw_components = self.folded
        ram = cycle.ram_z_mm
        objects = list(self.fixed)
        if self.beam is not None:
            objects.append(("BEAM", "beam", self._moved(
                self.beam, 0, 0, ram + self.beam_offset,
            )))
        for sid, kind, shape in self.clamps:
            check_budget()
            objects.append((sid, kind, self._moved(shape, 0, 0, ram)))

        pair = self.operation_tool_meshes.get(operation)
        if pair is None:
            return {"findings": [], "unresolved": [{
                "operation": operation, "tool": "machine_scene",
                "component": "operation_tooling", "reason": "missing_operation_tool_meshes",
            }], "slivers": []}
        for kind, (tool, _triangles) in pair.items():
            check_budget()
            shape = (
                set_punch_ram_z(tool, ram).machine_shape
                if kind == "punch" else tool.machine_shape
            )
            objects.append((operation, kind, shape))

        components, proxy_stats = transform_components_for_scene(
            raw_components, placement, objects,
            lambda shape: _apply_rigid_transform(shape, placement, self.App),
            check_budget,
        )
        self.trace("COMPONENT_ENVELOPE_SCREEN", operation=operation, **proxy_stats)

        base = dict(
            operation=operation, bend=cycle.active_bend_id, active_station=operation,
            phase=phase.value, fraction=fraction, angle_deg=cycle.current_angle_deg,
            ram_z_mm=ram,
            sampled_machine_pose=dict(
                angles_deg=dict(state.angles), rotation=placement.rotation,
                translation=placement.translation,
            ),
            evidence="SAMPLED_NATIVE_MACHINE_COMPONENT_COMMON",
        )
        result = {"findings": [], "unresolved": [], "slivers": []}
        if "MACHINE_BODY_CAD_UNAVAILABLE" in self.unchecked:
            result["unresolved"].append(dict(
                base, tool="machine_frame", component="machine_body",
                reason="MACHINE_BODY_CAD_UNAVAILABLE",
            ))
        skip = set(skip) | {
            pair_key for op, pair_key in self.reported if op == operation
        }
        for verdict, pair_key, data in volume_candidates(
            components, objects, phase=phase, fraction=fraction,
            active_station=operation, active_bend=cycle.active_bend_id,
            min_overlap=min_overlap, skip=skip, check_budget=check_budget,
        ):
            sid, kind, component, _transfer = pair_key
            hit = dict(base, station=sid, tool=kind, component=component, **data)
            if verdict == "hit":
                result["findings"].append(hit)
                self.reported.add((operation, pair_key))
                self.trace("MACHINE_SCENE_COLLISION", hit=hit)
            elif verdict == "sliver":
                result["slivers"].append(hit)
            else:
                result["unresolved"].append(hit)
        return result
