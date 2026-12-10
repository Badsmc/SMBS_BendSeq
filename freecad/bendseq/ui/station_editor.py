"""Native Tasks editor for preparing station layouts for the current part."""
from dataclasses import replace, asdict
from math import dist
from queue import Queue, Empty
from threading import Event, Thread
import traceback
from uuid import uuid4

from freecad.bendseq.core.kinematics2d.bending_stations import BendingStation, StationSetup
from freecad.bendseq.core.kinematics2d.segment_assembly_planner import read_inventory
from freecad.bendseq.core.kinematics2d.station_layout import (
    auto_layout_stations, calculate_station_segments, validate_station_layout,
)
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event


def show_station_editor(workspace, embed):
    from freecad.bendseq.commands.pressbrake_2d import _qt
    from freecad.bendseq.user_data_migration import relocated_path

    core, gui, qt = _qt()
    session = workspace.session
    if session is None:
        workspace.status.setText(tr("load_a_part_before_calculating_a_layout"))
        return
    dialog = qt.QDialog(workspace)
    layout = qt.QVBoxLayout(dialog)
    notice = qt.QLabel(tr("stations_draft_notice"))
    notice.setWordWrap(True)
    layout.addWidget(notice)
    form = qt.QFormLayout()
    layout.addLayout(form)

    def number(value=0.0, minimum=0.0):
        field = qt.QDoubleSpinBox()
        field.setRange(minimum, 100000.0)
        field.setDecimals(2)
        field.setValue(value)
        return field

    saved = session.station_draft
    x_min = number(saved.machine_x_mm[0] if saved else 0.0, -100000.0)
    x_max = number(saved.machine_x_mm[1] if saved else 0.0, -100000.0)
    gap = number(saved.minimum_gap_mm if saved else 0.0)
    for label, field in (("stations_machine_left", x_min), ("stations_machine_right", x_max),
                         ("stations_min_gap", gap)):
        form.addRow(tr(label), field)
    selected = qt.QComboBox()
    form.addRow(tr("stations_station"), selected)
    name = qt.QLineEdit()
    x_position = number(minimum=-100000.0)
    working_length = number(minimum=0.01)
    punch, die = qt.QComboBox(), qt.QComboBox()
    reverse, enabled = qt.QCheckBox(), qt.QCheckBox()
    enabled.setChecked(True)
    for kind, field in (("punch", punch), ("die", die)):
        for tool in workspace.tool_library.list_tools(kind.upper()):
            field.addItem(tool.name, tool)
    for label, field in (("name", name), ("punch", punch), ("die", die),
                         ("stations_x", x_position), ("stations_span", working_length),
                         ("stations_reverse_punch", reverse), ("enabled", enabled)):
        form.addRow(tr(label), field)
    section_info = qt.QLabel()
    section_info.setWordWrap(True)
    layout.addWidget(section_info)

    scene = qt.QGraphicsScene(dialog)
    class StationChart(qt.QGraphicsView):
        drag_start = None

        def mousePressEvent(self, event):
            point = event.position().toPoint() if hasattr(event, "position") else event.pos()
            item = self.itemAt(point)
            if event.button() == core.Qt.LeftButton and item is not None and item.data(0):
                self.drag_start = item.data(0), self.mapToScene(point).x()
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseReleaseEvent(self, event):
            if self.drag_start is None:
                super().mouseReleaseEvent(event)
                return
            station_id, start = self.drag_start
            self.drag_start = None
            point = event.position().toPoint() if hasattr(event, "position") else event.pos()
            index = selected.findData(station_id)
            if index >= 0:
                selected.setCurrentIndex(index)
                lo, hi = session.station_draft.machine_x_mm
                delta = (self.mapToScene(point).x() - start) * (hi - lo) / 900
                if abs(delta) >= 0.01:
                    x_position.setValue(x_position.value() + delta)
                    save("move")
            event.accept()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if session.station_draft is not None:
                self.fitInView(scene.sceneRect(), core.Qt.KeepAspectRatio)

    chart = StationChart(scene)
    chart.setMinimumHeight(110)
    chart.setMaximumHeight(140)
    layout.addWidget(chart)

    operation = qt.QComboBox()
    for step in session.controller.operation_steps:
        operation.addItem(step.operation_id, step.operation_id)
    assigned = qt.QComboBox()
    assignment_form = qt.QFormLayout()
    layout.addLayout(assignment_form)
    assignment_form.addRow(tr("operation"), operation)
    assignment_form.addRow(tr("stations_station"), assigned)
    feedback = qt.QLabel()
    feedback.setWordWrap(True)
    layout.addWidget(feedback)
    from freecad.bendseq.core.kinematics2d.auto_station_selection import plan_stations
    from freecad.bendseq.core.kinematics2d.auto_tool_selection import BendRequirement
    from freecad.bendseq.core.kinematics2d.bending_technology import Material, TechnologyInputs
    from freecad.bendseq.core.geometry_backend.io.tooling_library import ToolingLibrary
    from freecad.bendseq.ui.native_preferences import NativePreferences
    auto_form = qt.QFormLayout()
    max_stations = qt.QSpinBox()
    max_stations.setRange(1, 10)
    max_stations.setValue(3)
    material = qt.QComboBox()
    material.addItem(tr("auto_tool_material_unknown"), None)
    for row in NativePreferences(core).value("materials/Profiles", [], type=list):
        try:
            item = Material(**row)
            material.addItem(item.name, item)
        except (TypeError, ValueError) as exc:
            debug_event("AUTO_TOOL_MATERIAL_INVALID", error=str(exc), record=row)
    machine_limit = number()
    machine_limit.setSuffix(" kN")
    auto_form.addRow(tr("auto_station_max"), max_stations)
    auto_form.addRow(tr("auto_tool_materials"), material)
    auto_form.addRow(tr("auto_tool_machine_limit"), machine_limit)
    layout.addLayout(auto_form)
    auto_button = qt.QPushButton(tr("auto_station_search"))
    auto_stop = qt.QPushButton(tr("auto_tool_stop"))
    auto_stop.setEnabled(False)
    layout.addWidget(auto_button)
    full_check=qt.QCheckBox("FAST + Mesh")
    full_check.setChecked(False)
    layout.addWidget(full_check)
    layout.addWidget(auto_stop)
    full_choices=qt.QComboBox()
    full_apply=qt.QPushButton(tr("auto_tool_apply")+" + "+tr("apply_unverified_sequence"))
    full_apply.setEnabled(False)
    layout.addWidget(full_choices)
    layout.addWidget(full_apply)
    full_state={}
    auto_timer = core.QTimer(dialog)
    auto_timer.setInterval(100)
    auto_state = {"cancel": None, "queue": None, "snapshot": None, "run": None}

    def current_station():
        setup = session.station_draft
        station_id = selected.currentData()
        return next((s for s in setup.stations if s.station_id == station_id), None) if setup else None

    def draw():
        scene.clear()
        setup = session.station_draft
        if setup is None:
            return
        start, end = setup.machine_x_mm
        scale = 900 / (end - start)
        scene.setSceneRect(0, -4, 900, 88)
        scene.addLine(0, 67, 900, 67)
        for station in setup.stations:
            color = gui.QColor(station.color if station.enabled else "#888888")
            for kind, y in (("punch", 22), ("die", 46)):
                for lo, hi in station.spans_xm(kind):
                    rect = scene.addRect((lo - start) * scale, y, (hi - lo) * scale,
                                         13, gui.QPen(color), gui.QBrush(color))
                    rect.setData(0, station.station_id)
                    rect.setToolTip(f"{station.name} · {tr(kind)} · {lo:g}–{hi:g} mm")
        try:
            cfg = workspace._current_clamp_config()
        except (OSError, ValueError) as exc:
            feedback.setText(str(exc))
            return
        for center in cfg.centres_mm:
            lo = max(start, center - cfg.width_mm / 2)
            hi = min(end, center + cfg.width_mm / 2)
            if hi > lo:
                scene.addRect((lo - start) * scale, 1, (hi - lo) * scale, 9)
        chart.fitInView(scene.sceneRect(), core.Qt.KeepAspectRatio)

    def refresh_assignment(*_args):
        setup = session.station_draft
        assigned.clear()
        assigned.addItem("—", None)
        if setup is not None:
            for station in setup.stations:
                if station.enabled:
                    assigned.addItem(station.name, station.station_id)
            station = setup.assigned_station(operation.currentData())
            if station is not None:
                assigned.setCurrentIndex(assigned.findData(station.station_id))

    def load_fields(*_args):
        refresh_assignment()
        station = current_station()
        if station is None:
            section_info.clear()
            return
        name.setText(station.name)
        x_position.setValue(station.x_mm)
        coverage = station.working_intervals()
        working_length.setValue(max((hi - lo for lo, hi in coverage), default=0.01))
        reverse.setChecked(station.punch_reversed)
        enabled.setChecked(station.enabled)
        for field, tool_id in ((punch, station.punch_id), (die, station.die_id)):
            field.setCurrentIndex(next((i for i in range(field.count())
                if field.itemData(i).tool_id == tool_id), -1))
        rows = []
        for kind in ("punch", "die"):
            sections = ", ".join(f"{size:g}×{count}"
                                 for size, count in station.segments(kind).items())
            rows.append(f"{tr(kind)}  {sections}")
        rows.append(", ".join(op for op, station_id in session.station_draft.assignments
                              if station_id == station.station_id))
        section_info.setText("\n".join(rows))

    def refresh(station_id=None):
        selected.blockSignals(True)
        selected.clear()
        for station in session.station_draft.stations:
            selected.addItem(station.name, station.station_id)
        index = selected.findData(station_id)
        if index >= 0:
            selected.setCurrentIndex(index)
        selected.blockSignals(False)
        load_fields()
        draw()

    def draft():
        old = session.station_draft
        return StationSetup(
            (x_min.value(), x_max.value()), old.stations if old else (),
            gap.value(), old.assignments if old else (),
        )

    def stock():
        return {
            (kind, field.itemData(i).tool_id): read_inventory(
                relocated_path(field.itemData(i).source_file))
            for kind, field in (("punch", punch), ("die", die))
            for i in range(field.count())
        }

    def save(action):
        if auto_timer.isActive():
            return
        if workspace.session is not session:
            dialog.reject()
            return
        try:
            setup = draft()
            previous = current_station()
            selected_id = selected.currentData()
            inventory = stock()
            clamps = workspace._current_clamp_config()
            if action == "layout":
                setup = auto_layout_stations(setup, inventory, clamps)
            elif action == "auto_assign":
                from freecad.bendseq.core.kinematics2d.station_assignment import suggest_station_assignments
                validate_station_layout(setup, inventory, clamps)
                profiles={(kind,field.itemData(i).tool_id):field.itemData(i)
                          for kind,field in (("punch",punch),("die",die)) for i in range(field.count())}
                result=suggest_station_assignments(setup,session.controller,profiles,
                    workspace._effective_operation_orientation_map(),session.panel_vertices_xy)
                setup=result.setup
                debug_event("STATION_ASSIGNMENT_PROPOSED",assignments=dict(setup.assignments),
                            changes=result.station_changes,travel_mm=result.travel_mm,
                            rejected=result.rejected,evidence=result.evidence)
            elif action == "remove":
                setup = replace(setup,
                    stations=tuple(s for s in setup.stations if s.station_id != selected_id),
                    assignments=tuple(pair for pair in setup.assignments if pair[1] != selected_id))
            elif action == "move":
                if previous is None:
                    return
                setup = replace(setup, stations=tuple(
                    replace(station, x_mm=x_position.value()) if station.station_id == selected_id
                    else station for station in setup.stations))
            elif action == "assign":
                op_id = operation.currentData()
                if op_id not in {step.operation_id for step in session.controller.operation_steps}:
                    raise ValueError(tr("stations_stale_operation"))
                assignments = dict(setup.assignments)
                assignments.pop(op_id, None)
                if assigned.currentData() is not None:
                    assignments[op_id] = assigned.currentData()
                setup = replace(setup, assignments=tuple(assignments.items()))
            else:
                tools = punch.currentData(), die.currentData()
                if not all(tools):
                    raise ValueError(tr("stations_choose_tools"))
                p, d = tools
                duplicate = action == "duplicate"
                new = previous is None or action == "add" or duplicate
                selected_id = uuid4().hex if new else previous.station_id
                span = working_length.value()
                # An empty station is never committed. The nominal interval
                # below is only an input to the real stock planner.
                nominal = ((-span / 2, span / 2),)
                label = name.text().strip() or f"S{len(setup.stations) + 1}"
                setup = replace(setup, assignments=tuple(
                    pair for pair in setup.assignments
                    if pair[1] != selected_id or enabled.isChecked()))
                if duplicate and previous is not None:
                    station = replace(previous, station_id=selected_id, name=label,
                                      x_mm=x_position.value(), enabled=enabled.isChecked())
                else:
                    station = BendingStation(
                        selected_id, label, p.tool_id, d.tool_id, x_position.value(),
                        nominal, nominal, reverse.isChecked(), enabled.isChecked(),
                    )
                    station = calculate_station_segments(setup, station, span, inventory, clamps)
                stations = setup.stations + (station,) if new else tuple(
                    station if s.station_id == selected_id else s for s in setup.stations)
                setup = replace(setup, stations=stations)
            validate_station_layout(setup, inventory, clamps)
        except (ValueError, TypeError, OSError) as exc:
            debug_event("STATION_LAYOUT_REJECTED", action=action, error=str(exc))
            feedback.setText(str(exc))
            return
        session.station_draft = setup
        workspace._invalidate_station_draft_evidence()
        workspace._update_station_assignment_column()
        refresh(selected_id)
        feedback.setText(tr("stations_assignment_unchecked") if action=="auto_assign" else tr("stations_layout_saved"))

    for key, action in (
        ("stations_add", "add"), ("stations_duplicate", "duplicate"),
        ("stations_calculate", "calculate"), ("stations_move", "move"), ("remove", "remove"),
        ("stations_auto_layout", "layout"), ("stations_assign", "assign"),
        ("stations_auto_assign","auto_assign"),
    ):
        button = qt.QPushButton(tr(key))
        button.clicked.connect(lambda _checked=False, action=action: save(action))
        layout.addWidget(button)
    def template(load):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from freecad.bendseq.core.kinematics2d.station_persistence import decode_station_setup,encode_station_setup
        if auto_timer.isActive() or workspace.session is not session or workspace._task_progress_busy:
            return
        picker=qt.QFileDialog.getOpenFileName if load else qt.QFileDialog.getSaveFileName
        filename,_=picker(dialog,tr("stations_template"),"","JSON (*.json)")
        if not filename:
            return
        path=Path(filename)
        try:
            if load:
                if session.station_draft and session.station_draft.stations:
                    if qt.QMessageBox.question(dialog,tr("stations_template"),tr("auto_station_replace"),
                            qt.QMessageBox.Yes|qt.QMessageBox.No,qt.QMessageBox.No)!=qt.QMessageBox.Yes:
                        return
                with path.open("rb") as content:
                    data=content.read(1024*1024+1)
                if len(data)>1024*1024:
                    raise ValueError("Station template exceeds 1 MiB")
                setup=decode_station_setup(json.loads(data))
                validate_station_layout(setup,stock(),workspace._current_clamp_config())
                session.station_draft=setup
                x_min.setValue(setup.machine_x_mm[0])
                x_max.setValue(setup.machine_x_mm[1])
                gap.setValue(setup.minimum_gap_mm)
                workspace._invalidate_station_draft_evidence()
                workspace._update_station_assignment_column()
                refresh()
            else:
                setup=session.station_draft
                if setup is None:
                    raise ValueError(tr("stations_preview_requires_layout"))
                if path.suffix.lower()!=".json":
                    path=path.with_suffix(".json")
                with TemporaryDirectory(dir=path.parent) as tmp:
                    output=Path(tmp)/"layout.json"
                    output.write_text(json.dumps(encode_station_setup(setup),ensure_ascii=False,
                                      indent=2,allow_nan=False),encoding="utf-8")
                    output.replace(path)
            debug_event("STATION_TEMPLATE_RESULT",load=load,path=str(path),evidence="UNVERIFIED")
            feedback.setText(tr("stations_template_loaded" if load else "stations_template_saved"))
        except Exception as exc:
            debug_event("STATION_TEMPLATE_ERROR",load=load,error=str(exc),traceback=traceback.format_exc())
            feedback.setText(str(exc))
    for key,load in (("stations_template_save",False),("stations_template_load",True)):
        button=qt.QPushButton(tr(key))
        button.clicked.connect(lambda _checked=False,load=load:template(load))
        layout.addWidget(button)

    def auto_snapshot():
        if workspace.session is not session or not session.can_reorder() or workspace._task_progress_busy or workspace.playing or workspace.timer.isActive():
            raise ValueError(tr("auto_tool_stale"))
        operations = tuple(session.controller.operation_steps)
        catalog = ToolingLibrary(workspace.tool_library.library_root).list_tools()
        requirements = tuple(BendRequirement(step.operation_id,
            dist(*session.fold_state.bends[step.bend_id].axis_xyz),
            session.local_bend_dimensions_mm.get(step.bend_id),
            getattr(session.fold_state.bends[step.bend_id].bend_zone,"thickness_mm",None),
            step.target_angle_deg if step.kind == "SINGLE" else None) for step in operations)
        # Include source and sidecar changes, in addition to the parsed stock.
        def stamp(path):
            if path is None:
                return None
            info = path.stat()
            return (str(path),info.st_size,info.st_mtime_ns)
        files = tuple((stamp(t.fcstd_path),stamp(t.sidecar_path)) for t in catalog.all_tools())
        return (session.station_draft, operations, requirements, catalog,
                workspace._current_clamp_config(), (x_min.value(),x_max.value()),
                gap.value(), TechnologyInputs(material.currentData(),machine_limit.value() or None),
                max_stations.value(),files,repr(workspace.cycle_config),
                repr(workspace.backgauge_model),
                tuple(sorted(workspace._selected_operation_weights().to_dict().items())),
                tuple(sorted(workspace._manual_operation_orientation_overrides.items())),
                tuple(sorted(workspace._manual_orientation_overrides.items())),
                tuple(sorted(workspace._fast_advisory_orientation_keys)))

    def auto_start(*_):
        if auto_timer.isActive():
            return
        if session.station_draft is not None and session.station_draft.stations:
            if qt.QMessageBox.question(dialog,tr("auto_station_search"),
                    tr("auto_station_replace"),qt.QMessageBox.Yes|qt.QMessageBox.No,
                    qt.QMessageBox.No) != qt.QMessageBox.Yes:
                return
        run = uuid4().hex
        try:
            snap = auto_snapshot()
            StationSetup(snap[5],minimum_gap_mm=snap[6])
        except Exception as exc:
            debug_event("AUTO_TOOL_STATION_START_ERROR",run_id=run,error=str(exc),traceback=traceback.format_exc())
            feedback.setText(str(exc))
            return
        cancel,queue = Event(),Queue()
        full_state.clear()
        full_choices.clear()
        full_apply.setEnabled(False)
        auto_state.update(cancel=cancel,queue=queue,snapshot=snap,run=run,full=full_check.isChecked())
        def worker():
            def trace(event,**data):
                debug_event("AUTO_TOOL_"+event,run_id=run,**data)
            try:
                result = plan_stations(snap[2],snap[3],snap[4],snap[5],snap[6],
                    technology=snap[7],max_stations=snap[8],cancelled=cancel.is_set,trace=trace)
                queue.put((result,None))
            except Exception as exc:
                trace("STATION_SEARCH_ERROR",error=str(exc),traceback=traceback.format_exc())
                queue.put((None,str(exc)))
        auto_button.setEnabled(False)
        full_check.setEnabled(False)
        auto_stop.setEnabled(True)
        feedback.setText(tr("auto_tool_searching"))
        auto_timer.start()
        Thread(target=worker,daemon=True,name="BendSeqStationSelection").start()

    def auto_poll():
        try:
            result,error = auto_state["queue"].get_nowait()
        except Empty:
            return
        auto_timer.stop()
        auto_button.setEnabled(True)
        full_check.setEnabled(True)
        auto_stop.setEnabled(False)
        run = auto_state["run"]
        if error or auto_state["cancel"].is_set() or result.setup is None:
            feedback.setText(error or ("CANCELLED" if auto_state["cancel"].is_set() else result.status))
            return
        try:
            if auto_snapshot() != auto_state["snapshot"]:
                raise ValueError(tr("auto_tool_stale"))
            if auto_state.get("full"):
                review_full(result,auto_state["snapshot"],run)
                return
            # Revalidate against the editor's actual inventory before replacing the draft.
            validate_station_layout(result.setup,stock(),workspace._current_clamp_config())
            session.station_draft = result.setup
            workspace._invalidate_station_draft_evidence()
            workspace._update_station_assignment_column()
            refresh()
            feedback.setText(tr("auto_station_draft_result",count=len(result.setup.stations))
                             +"\n"+"; ".join(result.warnings))
            debug_event("AUTO_TOOL_STATION_DRAFT_APPLIED",run_id=run,setup=asdict(result.setup),
                        evidence=result.status,elapsed_s=result.elapsed_s)
        except Exception as exc:
            debug_event("AUTO_TOOL_STATION_APPLY_ERROR",run_id=run,error=str(exc),traceback=traceback.format_exc())
            feedback.setText(str(exc))

    def review_full(result,snap,run):
        from freecad.bendseq.core.kinematics2d.station_plan_review import review_plans
        from freecad.bendseq.core.kinematics2d.auto_tool_apply import pinned_orientations
        from freecad.bendseq.ui.mesh_preferences import mesh_defaults
        from freecad.bendseq.core.kinematics2d.physical_validation_25d import _source_path
        setups=result.alternatives or (result.setup,)
        profiles={}
        auto_button.setEnabled(False)
        full_check.setEnabled(False)
        workspace._set_task_busy(True)
        try:
            inventory=stock()
            for setup in setups:
                for station in setup.stations:
                    for kind,tool_id in (("punch",station.punch_id),("die",station.die_id)):
                        key=kind,tool_id
                        if key not in profiles:
                            profile=workspace.tool_library.load_tool(tool_id,kind.upper(),use_cache=False)
                            if _source_path(profile) is None:
                                raise ValueError(tr("stations_preview_requires_cad",tool=tool_id))
                            profiles[key]=profile
            pins=pinned_orientations(snap[1],dict(snap[13]),dict(snap[14]),set(snap[15]))
            budget,overlap=mesh_defaults()
            def progress(index,count,operation):
                workspace.status.setText(f"Station Mesh {index+1}/{count}: {operation}")
                qt.QApplication.processEvents(core.QEventLoop.ExcludeUserInputEvents)
            reviews=review_plans(session,setups,profiles,inventory,snap[4],pins,dict(snap[12]),
                workspace.cycle_config,library_root=workspace.tool_library.library_root,
                backgauge_model=workspace.backgauge_model,mesh_budget_s=budget,min_overlap_mm3=overlap,
                trace=lambda e,**d:debug_event("AUTO_TOOL_FULL_"+e,run_id=run,**d),progress=progress)
        finally:
            workspace._set_task_busy(False)
            auto_button.setEnabled(True)
            full_check.setEnabled(True)
        if auto_snapshot()!=snap:
            raise ValueError(tr("auto_tool_stale"))
        full_state.update(snapshot=snap,reviews=reviews,pins=pins,run=run)
        for item in reviews:
            tools=" / ".join(f"{s.station_id}:{s.punch_id}+{s.die_id}" for s in item.setup.stations)
            full_choices.addItem(item.status+" | "+tools+" | "+"→".join(item.candidate.operation_ids))
        full_apply.setEnabled(bool(reviews))
        feedback.setText("\n".join(f"{i+1}. {item.status}" for i,item in enumerate(reviews))
                         +"\n"+tr("station_mesh_scope"))

    def apply_full():
        try:
            if not full_state or auto_snapshot()!=full_state["snapshot"]:
                raise ValueError(tr("auto_tool_stale"))
            index=full_choices.currentIndex()
            if index<0: return
            item=full_state["reviews"][index]
            if item.status in ("CONFIRMED_COLLISION","ERROR"):
                feedback.setText(item.status)
                return
            snap,pins,run=full_state["snapshot"],full_state["pins"],full_state["run"]
            validate_station_layout(item.setup,stock(),workspace._current_clamp_config())
            old=session.station_draft
            dialog.accept()
            def apply():
                try:
                    if workspace.session is not session or session.station_draft!=old or tuple(session.controller.operation_steps)!=snap[1] or not session.can_reorder():
                        raise ValueError(tr("auto_tool_stale"))
                    session.station_draft=item.setup
                    if workspace._apply_fast_sequence_candidate(item.candidate,session.controller,snap[1],pins,index,station_setup=item.setup) is not True:
                        session.station_draft=old
                        workspace._invalidate_station_draft_evidence()
                        workspace._update_station_assignment_column()
                        raise ValueError(tr("auto_tool_apply_error"))
                    debug_event("AUTO_TOOL_FULL_APPLY",run_id=run,status=item.status,setup=asdict(item.setup),
                                candidate=item.candidate.to_dict(),evidence="HISTORICAL_SAMPLED_RECHECK_REQUIRED")
                except Exception as exc:
                    debug_event("AUTO_TOOL_FULL_APPLY_ERROR",run_id=run,error=str(exc),traceback=traceback.format_exc())
                    if workspace._playback_alive(): workspace.status.setText(str(exc))
            core.QTimer.singleShot(0,apply)
        except Exception as exc:
            feedback.setText(str(exc))
    full_apply.clicked.connect(apply_full)

    def auto_cancel(*_):
        if auto_state["cancel"] is not None and auto_timer.isActive():
            auto_state["cancel"].set()
            debug_event("AUTO_TOOL_STATION_CANCEL_REQUESTED",run_id=auto_state["run"])

    auto_button.clicked.connect(auto_start)
    auto_stop.clicked.connect(auto_cancel)
    auto_timer.timeout.connect(auto_poll)
    dialog.finished.connect(auto_cancel)
    transfer_timer = core.QTimer(dialog)

    def stop_transfer(*_args):
        transfer_timer.stop()
        if getattr(workspace, "_station_transfer_timer", None) is transfer_timer:
            workspace._station_transfer_timer = None

    dialog.finished.connect(stop_transfer)

    def preview(animate=False, whole_cycle=False):
        if auto_timer.isActive():
            return
        if workspace.session is not session:
            dialog.reject()
            return
        try:
            feedback.setText(workspace._show_installed_station_preview(
                operation.currentData(), transfer_timer=transfer_timer if animate else None,
                cycle_timer=transfer_timer if whole_cycle else None,
            ))
        except Exception as exc:
            feedback.setText(str(exc))

    preview_button = qt.QPushButton(tr("stations_preview"))
    preview_button.clicked.connect(lambda: preview())
    layout.addWidget(preview_button)
    transfer_button = qt.QPushButton(tr("stations_transfer_preview"))
    transfer_button.clicked.connect(lambda: preview(True))
    layout.addWidget(transfer_button)

    def toggle_cycle():
        if transfer_timer.isActive():
            stop_transfer()
        else:
            preview(whole_cycle=True)

    cycle_button = qt.QPushButton(tr("stations_cycle_preview"))
    cycle_button.clicked.connect(toggle_cycle)
    layout.addWidget(cycle_button)
    mesh_button = qt.QPushButton(tr("station_mesh_check"))
    def check_stations():
        if auto_timer.isActive():
            return
        stop_transfer()
        mesh_button.setEnabled(False)
        try:
            feedback.setText(workspace._run_station_mesh_check())
        except Exception as exc:
            feedback.setText(str(exc))
        finally:
            mesh_button.setEnabled(True)
    mesh_button.clicked.connect(check_stations)
    layout.addWidget(mesh_button)
    fast_button = qt.QPushButton(tr("station_fast_search"))
    fast_choices = qt.QComboBox()
    fast_apply = qt.QPushButton(tr("apply_unverified_sequence"))
    fast_apply.setEnabled(False)
    fast_state = {}
    def search_station_fast():
        if auto_timer.isActive():
            return
        stop_transfer()
        fast_choices.clear()
        fast_apply.setEnabled(False)
        fast_state.clear()
        try:
            snap=auto_snapshot()
            result,operations,pinned,run=workspace._run_station_fast_search()
            fast_state.update(snapshot=snap,result=result,operations=operations,pinned=pinned,run=run)
            for candidate in result.candidates:
                fast_choices.addItem(" → ".join(candidate.operation_ids)+f" | {candidate.estimated_cost:g}")
            fast_apply.setEnabled(bool(result.candidates))
            feedback.setText(tr("station_fast_scope")+"\n"+str(result.report.status)
                             +"\n"+"; ".join(str(x) for x in result.rejected))
        except Exception as exc:
            feedback.setText(str(exc))
    def apply_station_fast():
        try:
            if not fast_state or auto_snapshot()!=fast_state["snapshot"]:
                raise ValueError(tr("auto_tool_stale"))
            from freecad.bendseq.core.kinematics2d.auto_tool_apply import pinned_orientations
            if pinned_orientations(fast_state["operations"],workspace._manual_operation_orientation_overrides,
                workspace._manual_orientation_overrides,workspace._fast_advisory_orientation_keys)!=fast_state["pinned"]:
                raise ValueError(tr("auto_tool_stale"))
            idx=fast_choices.currentIndex()
            if idx<0:
                return
            candidate=fast_state["result"].candidates[idx]
            setup=session.station_draft
            operations=fast_state["operations"]
            pinned=fast_state["pinned"]
            run=fast_state["run"]
            dialog.accept()
            def apply():
                try:
                    ok=workspace._apply_fast_sequence_candidate(candidate,session.controller,
                        operations,pinned,idx,station_setup=setup)
                    debug_event("STATION_FAST_APPLY",run_id=run,success=ok is True,
                                candidate=candidate.to_dict(),evidence="UNVERIFIED")
                except Exception as exc:
                    debug_event("STATION_FAST_APPLY_ERROR",run_id=run,error=str(exc),traceback=traceback.format_exc())
            core.QTimer.singleShot(0,apply)
        except Exception as exc:
            feedback.setText(str(exc))
    fast_button.clicked.connect(search_station_fast)
    fast_apply.clicked.connect(apply_station_fast)
    layout.addWidget(fast_button)
    layout.addWidget(fast_choices)
    layout.addWidget(fast_apply)
    pdf_button = qt.QPushButton(tr("station_pdf_title"))
    def export_pdf():
        if auto_timer.isActive():
            return
        try:
            dialog.accept()
            core.QTimer.singleShot(0,workspace._save_bend_instructions_pdf)
        except Exception as exc:
            feedback.setText(str(exc))
    pdf_button.clicked.connect(export_pdf)
    layout.addWidget(pdf_button)
    selected.currentIndexChanged.connect(load_fields)
    operation.currentIndexChanged.connect(refresh_assignment)
    if saved is not None:
        refresh()
    embed(workspace, dialog, tr("stations_title"), "station_editor")
    draw()
