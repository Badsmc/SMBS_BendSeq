"""Backgauge stations, envelopes and preview positions."""
from __future__ import annotations

import math
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.press_cycle import CycleExecutionMode


def backgauge_preview_mixin(_warn):
    class BackgaugePreview:
        def open_backgauge_dialog(self):
            from freecad.bendseq.commands.backgauge_dialog import (
                show_backgauge_settings,
            )
            show_backgauge_settings(self)

        def _backgauge_stations(self):
            model = self.backgauge_model
            stations = (model.cad_station_xm_mm,)
            if model.cad_second_station_xm_mm is not None:
                stations += (model.cad_second_station_xm_mm,)
            return stations

        def _gauge_target_section(self, orientations, index, tooling, bounds=None):
            from ..core.kinematics2d.gauge_preview import finger_limits
            bid = self.session.controller.operation_at(index).bend_id
            machine = getattr(getattr(self, "_preview_3d", None), "_machine", None)
            width = getattr(machine, "ram_mount_width", 0.)
            limits = None
            if bounds is None:
                bounds = self._gauge_limit_geometry(index, tooling)[0]
            if width:
                offset = getattr(tooling or self._gauge_tooling(index), "station_xm_mm", 0.)
                left, right = finger_limits(width, bounds)
                half = math.dist(*self.session.fold_state.bends[bid].axis_xyz)/2
                if offset-half < left or offset+half > right:
                    limits = left-offset, right-offset
            targets, lower = self._sequenced_gauge_envelopes(orientations, limits, bounds)
            op_id = self.session.controller.operation_at(index).operation_id
            stations, edges = targets.get(op_id, ((), ()))
            return stations, edges, lower.get(op_id, ())

        def _sequenced_gauge_envelopes(self, orientations, x_limits=None, bounds=None):
            """Cached projected geometry from signed preceding bends."""
            model, session = self.backgauge_model, self.session
            if (model is None or session is None or
                    not model.cad_geometry_enabled):
                return {}, {}
            finger_count = len(self._backgauge_stations())
            steps = session.controller.operation_steps
            only = getattr(self, "_trial_operation", None)
            strokes = {}
            if session.controller.has_stages:
                from ..core.kinematics2d.machine_pose_contract import operation_start_stroke
                tools = getattr(self, "_station_tools", self._operation_tools)()
                previous = {}
                for op in steps:
                    if op.bend_id in previous and (only is None or op.operation_id == only):
                        strokes[op.operation_id] = operation_start_stroke(
                            session.fold_state, op.bend_id, previous[op.bend_id],
                            tools.get(op.operation_id, self.tooling_setup))
                    previous[op.bend_id] = op.target_angle_deg
            key = (id(session), tuple(steps), tuple(strokes.items()), finger_count, model.fixed_spacing_mm,
                   tuple(sorted(orientations.items())), x_limits, bounds,
                   frozenset(self._fast_advisory_orientation_keys), only)
            cached = self._machine_gauge_envelope_cache
            if cached is not None and cached[0] == key:
                return cached[1]
            from freecad.bendseq.core.kinematics2d.gauge_preview import (
                GaugeProjectionCache, sequenced_gauge_envelopes,
            )
            projection_cache = getattr(self, "_gauge_projection_cache", None)
            if projection_cache is None:
                projection_cache = self._gauge_projection_cache = GaugeProjectionCache()
            lower = {}
            values, errors = sequenced_gauge_envelopes(
                session, start_strokes=strokes, lower_by_bend=lower, gauge_bounds=bounds, finger_count=finger_count, spacing_mm=model.fixed_spacing_mm,
                reverse_axis_by_bend=orientations, x_limits=x_limits,
                rear_frame_bend_ids=self._fast_advisory_orientation_keys, only_operation=only,
                projection_cache=projection_cache,
            )
            self._machine_gauge_envelope_cache = (key, (values, lower))
            for bend_id, reason in errors.items():
                _warn("Visual setup of CAD gauge for {} unavailable: {}"
                      .format(bend_id, reason))
            return values, lower

        def _gauge_tooling(self, index):
            steps = getattr(self.session.controller, "operation_steps", ())
            if not steps:
                return getattr(self, "tooling_setup", None)
            operation = steps[index]
            tools = getattr(self, "_station_tools", self._operation_tools)()
            return tools.get(operation.operation_id, self.tooling_setup)

        def _gauge_limit_geometry(self, index, tooling=None):
            from freecad.bendseq.ui.coin3d_machine import load_gauge_envelope
            bounds, face_span = load_gauge_envelope(self.tool_library.library_root)
            tooling = tooling or self._gauge_tooling(index)
            polygons = tooling.die_polygons_machine()
            outline = polygons[0] if polygons else ()
            bid = self.session.controller.operation_at(index).bend_id
            length = math.dist(*self.session.fold_state.bends[bid].axis_xyz)
            effective = tooling.effective_die_length_mm(length)
            spans = tooling.die_section_spans_xm
            if getattr(tooling, "station_layout", None):
                spans = tuple(p.span for p in tooling.station_layout.layout.row("die"))
                outline = tooling.station_layout.die_envelope or outline
            if not spans and effective is not None:
                x = getattr(tooling, "station_xm_mm", 0.)
                spans = ((x - effective / 2.0, x + effective / 2.0),)
            return bounds, face_span, outline, spans

        def _limit_gauge_height(self, index, position, preferred_z, *, stations=None, tooling=None):
            from freecad.bendseq.core.kinematics2d.gauge_motion_limits import bounded_gauge_height
            bounds, face_span, outline, spans = self._gauge_limit_geometry(index, tooling)
            if stations is None:
                stations = self._gauge_stations_for_index(index, tooling)
            if not self._stations_in_travel(stations, bounds):
                return None, tr("workpiece_edge_is_outside_the_backgauge_x_stations")
            model = self.backgauge_model
            result = bounded_gauge_height(
                position.z_mm, preferred_z, model.z_min_mm, model.z_max_mm,
                s_mm=position.s_mm,
                stations=stations,
                gauge_bounds=bounds, face_z_span=face_span,
                die_polygon=outline, die_spans=spans,
            )
            if result.z_mm is None:
                return None, tr("gauge_no_safe_z")
            from ..core.kinematics2d.gauge_preview import fingers_overlap
            note = tr("gauge_z_contact_unreachable") if not result.contact_possible else ""
            if fingers_overlap(stations, bounds):
                note = " · ".join(filter(None, (note, tr("pdf_contact_unconfirmed"))))
            from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugePosition2D
            return BackgaugePosition2D(position.s_mm, result.z_mm), note

        def _remember_stop(self, key, result):
            cache = self._backgauge_preview_cache
            if len(cache) >= 128 and key not in cache:
                cache.pop(next(iter(cache)))
            cache[key] = result
            return result

        def _stations_in_travel(self, stations, bounds):
            from ..core.kinematics2d.gauge_preview import finger_limits
            machine = getattr(getattr(self, "_preview_3d", None), "_machine", None)
            limits = finger_limits(getattr(machine, "ram_mount_width", 0.), bounds)
            return bool(stations) and (not limits or all(limits[0] <= x <= limits[1] for x in stations))

        def _available_stop_faces(self, index):
            from ..core.kinematics2d.gauge_seating import lower_stop
            geometry = self._gauge_limit_geometry(index)
            local, _, planes = self._gauge_target_section(
                self._effective_operation_orientation_map(), index, None, geometry[0])
            offset = getattr(self._gauge_tooling(index), "station_xm_mm", 0.)
            stations = tuple(x + offset for x in local)
            if not self._stations_in_travel(stations, geometry[0]):
                return ()
            return tuple(dict.fromkeys(p[:3] for p in planes
                         if lower_stop((p,), stations, self.backgauge_model, geometry)))

        def _backgauge_preview_position(self, index, tooling=None):
            """Shared setup position of the CAD stop face for the table and viewer."""
            model, session = self.backgauge_model, self.session
            if (model is None or session is None or
                    not model.cad_geometry_enabled):
                return None
            order = tuple(session.controller.operation_steps)
            if index < 0 or index >= len(order):
                return None
            if not model.automatic and model.part_label and model.part_label != session.part_label:
                return None
            orientations = self._effective_operation_orientation_map()
            key = (
                id(session), order, id(model), index,
                tuple(sorted(orientations.items())),
                frozenset(self._fast_advisory_orientation_keys),
                tuple(sorted((op, tuple(sorted(axes.items()))) for op, axes in
                             getattr(self, "_program_meta", {}).get("axes", {}).items())),
                getattr(self, "_trial_operation", None),
            )
            try:
                bounds = self._gauge_limit_geometry(index, tooling)
            except (OSError, ValueError, RuntimeError, AttributeError, TypeError) as exc:
                return None, tr("gauge_limit_geometry_unavailable", error=str(exc))
            machine = getattr(getattr(self, "_preview_3d", None), "_machine", None)
            setup = tooling or self._gauge_tooling(index)
            key += (bounds, getattr(machine, "ram_mount_width", 0.), getattr(setup, "station_xm_mm", 0.))
            if session.controller.has_stages and model.automatic:
                key += (id(getattr(setup, "die", None)), id(getattr(setup, "punch", None)))
            if key in self._backgauge_preview_cache:
                return self._backgauge_preview_cache[key]
            step = order[index]
            bend_id = step.bend_id
            axes = getattr(self, "_program_meta", {}).get("axes", {}).get(step.operation_id, {})
            if "X" in axes:
                from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
                target = BackgaugePosition2D(axes["X"], axes["R"])
                actual, note = self._limit_gauge_height(index, target, target.z_mm, tooling=tooling)
                if actual != target:
                    return None, note or tr("gauge_no_safe_z")
                return self._remember_stop(key, (actual, note))
            try:
                from freecad.bendseq.core.kinematics2d.gauge_preview import (
                    visual_gauge_target,
                )
                envelopes = ()
                if model.automatic:
                    local, envelopes, planes = self._gauge_target_section(
                        orientations, index, tooling, bounds[0])
                    from ..core.kinematics2d.gauge_seating import matching_planes
                    face = getattr(model, "surfaces", {}).get(step.operation_id)
                    if face is not None:
                        planes = matching_planes(planes, face)
                    if planes:
                        from ..core.kinematics2d.gauge_seating import lower_stop
                        offset = getattr(tooling or self._gauge_tooling(index), "station_xm_mm", 0.)
                        stations = tuple(x + offset for x in local)
                        if not self._stations_in_travel(stations, bounds[0]):
                            return self._remember_stop(key, (
                                None, tr("workpiece_edge_is_outside_the_backgauge_x_stations")))
                        trials = []
                        seat = lower_stop(planes, stations, model, bounds, trace=trials)
                        _desktop_debug_event("BACKGAUGE_LOWER_PLANES", bend=bend_id, operation=step.operation_id,
                                             stations_xm_mm=stations, trials=trials)
                        if seat:
                            result = seat[0], ""
                            return self._remember_stop(key, result)
                    if face:
                        return self._remember_stop(key, (None, tr("stop_unavailable")))
                key_id = step.operation_id if step.operation_id in model.positions else bend_id
                position, note = visual_gauge_target(model, key_id, envelopes, translate=tr)
                if position is not None:
                    requested_z = position.z_mm
                    previous = (self._backgauge_preview_position(index - 1)
                                if model.automatic and index > 0 and not getattr(self, "_trial_operation", None)
                                else None)
                    preferred = previous[0].z_mm if model.automatic and previous and previous[0] else position.z_mm
                    if model.automatic and planes:
                        # If the lower wall is blocked, do not skim the upper
                        # wall with the very edge of the finger to retain old Z.
                        preferred = requested_z
                    position, limited_note = self._limit_gauge_height(index, position, preferred, tooling=tooling)
                    note = " · ".join(filter(None, (note, limited_note)))
                    _desktop_debug_event(
                        "BACKGAUGE_SETUP_LIMITS", bend=bend_id, operation=step.operation_id,
                        requested_z_mm=requested_z,
                        actual_z_mm=position.z_mm if position else None,
                        z_min_mm=model.z_min_mm, z_max_mm=model.z_max_mm,
                        note=note,
                    )
                result = position, note
            except (ValueError, TypeError, KeyError) as exc:
                _warn("Visual gauge target unavailable for {}: {}".format(
                    bend_id, exc,
                ))
                result = None
            return self._remember_stop(key, result)

        def _coin_backgauge_positions(self, index, *, at_collision=False, tooling=None):
            """Read the existing machine setup and feed the Coin CAD fingers."""
            model, session = self.backgauge_model, self.session
            if (model is None or session is None or
                    not model.cad_geometry_enabled):
                return (), None, ""
            from ..bcode.runtime import playback_gauge
            recorded = None if at_collision else playback_gauge(self,index)
            start = recorded[0] if recorded else self._backgauge_preview_position(index, tooling)
            if start is None:
                return (), None, ""
            pos, note = start
            if pos is None:
                return (), None, note
            stations = recorded[1] if recorded else self._gauge_stations_for_index(index, tooling)
            s, z = pos.s_mm, pos.z_mm
            controller = self.press_cycle
            phase = getattr(getattr(controller, "phase", None), "value", "")
            if (not at_collision and phase == "TRANSFER"
                    and self.execution_mode == CycleExecutionMode.FULL_CYCLE
                    and index + 1 < session.controller.total_steps):
                following = playback_gauge(self,index+1)
                target = following[0] if following else self._backgauge_preview_position(index + 1)
                if target is not None and target[0] is not None:
                    from freecad.bendseq.core.kinematics2d.gauge_motion_limits import gauge_transfer
                    bounds, face_span, outline, spans = self._gauge_limit_geometry(index)
                    next_stations = following[1] if following else self._gauge_stations_for_index(index + 1)
                    transfer = gauge_transfer(
                        (s, z), (target[0].s_mm, target[0].z_mm), stations, next_stations,
                        controller.transfer_progress, model.z_min_mm, model.z_max_mm,
                        gauge_bounds=bounds, face_z_span=face_span,
                        die_polygon=outline, die_spans=spans)
                    if transfer is None:
                        return (), None, tr("gauge_no_safe_z")
                    s, z, stations = transfer
                    note = " · ".join(filter(None, (note, target[1])))
                    if 0 < controller.transfer_progress < 1:
                        from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
                        position, limit_note = self._limit_gauge_height(
                            index, BackgaugePosition2D(s,z), z, stations=stations, tooling=tooling)
                        note = " · ".join(filter(None, (note, limit_note)))
                        return (stations, (position.s_mm, position.z_mm), note) if position else ((), None, note)
            # Static positions have already passed the setup limits. Applying
            # the full die box again can lift a valid lower-wall contact.
            return stations, (s,z), note

        def _gauge_stations_for_index(self, index, tooling=None):
            if getattr(self, "_program_meta", {}).get("axes"):
                from ..bcode.machine_profiles import gauge_axes
                axes = gauge_axes(self, index)
                if "Z1" in axes:
                    return tuple(axes[k] for k in ("Z1", "Z2") if k in axes)
            if not self.backgauge_model.automatic:
                stations = self._backgauge_stations()
            else:
                orientations = self._effective_operation_orientation_map()
                stations = self._gauge_target_section(orientations, index, tooling)[0]
            x = getattr(tooling or self._gauge_tooling(index), "station_xm_mm", 0.)
            return tuple(value + x for value in stations)

    return BackgaugePreview

class SelectionGauge(backgauge_preview_mixin(lambda message: None)):
    """Read-only trial of the same approach and limits used by the viewer.

    No speculative orientation, station, or cache entry reaches the live panel.
    A bend's starting shape depends on preceding angles, not on their tooling.
    """

    def __init__(self, panel):
        self.session = panel.session
        self.backgauge_model = panel.backgauge_model
        self.tool_library = panel.tool_library
        self._program_meta = getattr(panel, "_program_meta", {})
        self._preview_3d = getattr(panel, "_preview_3d", None)
        self._fast_advisory_orientation_keys = panel._fast_advisory_orientation_keys
        self._trial_operation = None
        self._backgauge_preview_cache = {}
        self._projections = {}

    def _operation_tools(self, *, playback=False):
        return {self._trial_operation: self.tooling_setup}

    def _effective_operation_orientation_map(self):
        return {self._trial_operation: self._reverse}

    def __call__(self, index, setup, reverse):
        op = self.session.controller.operation_at(index).operation_id
        if self._trial_operation != op:
            self._projections.clear()
            self._backgauge_preview_cache.clear()
        self._trial_operation, self.tooling_setup, self._reverse = op, setup, reverse
        self._machine_gauge_envelope_cache = self._projections.get(reverse)
        stop = self._backgauge_preview_position(index, setup)
        self._projections[reverse] = self._machine_gauge_envelope_cache
        if not stop or stop[0] is None:
            return (1, 0, 0., 0.)
        position, note = stop
        return (0, int(bool(note)), position.s_mm, position.z_mm)
