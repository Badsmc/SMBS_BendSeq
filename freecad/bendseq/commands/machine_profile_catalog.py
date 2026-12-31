"""Named offline simulation machines; local catalogue, project-owned snapshots."""
from .machine_backend import backend
from dataclasses import replace
import json
import os
from tempfile import NamedTemporaryFile
from pathlib import Path

from .. import paths
from ..bcode.runtime import machine_settings, resolve_settings
from ..bcode.machine_profiles import check_gauge
from ..core.geometry_backend.io.clamp_validator import ClampValidatorError
from ..core.kinematics2d.backgauge_2d import BackgaugeModel2D
from ..ui.localization import bcode_error_text, tr

_MAX_PROFILES = 100
_MAX_BYTES = 2 * 1024 * 1024


def _name(name):
    if (not isinstance(name, str) or not name.strip() or len(name) > 80
            or name != name.strip() or not all(c.isprintable() for c in name)
            or name.upper() == "OFFLINE"):
        raise ValueError(tr("machine_profile_invalid_name"))
    return name


def capture(panel):
    cycle, clamps = machine_settings(panel)
    if clamps is None:
        raise ValueError(tr("invalid_configuration"))
    model = panel.backgauge_model
    if model is not None:
        # Reference surfaces/coordinates are part-specific, never catalogue data.
        model = replace(model, positions={}, surfaces={}, part_label="")
    data = dict(clamps=clamps.to_dict(), gauge=model.to_dict() if model else None,
                cycle=cycle)
    resolve(data)
    return data


def resolve(data):
    from types import SimpleNamespace
    if not isinstance(data, dict) or set(data) != {"clamps", "gauge", "cycle"}:
        raise ValueError(tr("invalid_configuration"))
    try:
        clamps, mode, cycle = resolve_settings(SimpleNamespace(
            clamps=data["clamps"], cycle=data["cycle"]))
        if clamps is None or cycle is None or mode is None:
            raise ValueError(tr("invalid_configuration"))
        gauge = BackgaugeModel2D.from_dict(data["gauge"]) if data["gauge"] is not None else None
        if gauge is not None and (gauge.positions or gauge.surfaces or gauge.part_label):
            raise ValueError(tr("invalid_configuration"))
    except (KeyError, TypeError, OverflowError, ClampValidatorError) as exc:
        raise ValueError(tr("invalid_configuration")) from exc
    return clamps, gauge, mode, cycle


def validate_entry(data):
    # Existing press records remain byte-compatible; machine types have
    # independent stores and can never be applied to one another.
    from ..folding_brake.profile import is_folding_record, FoldingProfile
    return FoldingProfile.from_record(data) if is_folding_record(data) else resolve(data)


def is_press_profile(data):
    from ..folding_brake.profile import is_folding_record
    return not is_folding_record(data)


class Catalogue:
    """One API, independent on-disk files for the two machine families.

    CNC must remain readable by the released press-only add-on, even after
    saving a manual profile. Mixed catalogues from experimental builds are
    split losslessly on first use; a failed migration never drops a record.
    """
    def __init__(self, path=None, *, folding=False):
        self.press_path = paths.configuration() / "machine_profiles.json" if path is None else Path(path)
        self.folding_path = self.press_path.with_name("folding_" + self.press_path.name)
        self.folding = folding
        self.path = self.folding_path if folding else self.press_path

    @staticmethod
    def _read_rows(path):
        try:
            with path.open("rb") as stream:
                raw = stream.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return {}
        if len(raw) > _MAX_BYTES:
            raise ValueError(tr("invalid_configuration"))
        def unique(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError(tr("invalid_configuration"))
                result[key] = value
            return result
        data = json.loads(raw, object_pairs_hook=unique)
        if (not isinstance(data, dict) or set(data) != {"version", "profiles"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["profiles"], dict) or len(data["profiles"]) > _MAX_PROFILES):
            raise ValueError(tr("invalid_configuration"))
        rows = data["profiles"]
        if len(set(key.casefold() for key in rows)) != len(rows):
            raise ValueError(tr("invalid_configuration"))
        for name in rows:
            _name(name)
        return rows

    @staticmethod
    def _validate_rows(rows, *, folding):
        for profile in rows.values():
            if is_press_profile(profile) == folding:
                raise ValueError(tr("invalid_configuration"))
            validate_entry(profile)
        return rows

    def _migrate(self, legacy):
        press = {name: data for name, data in legacy.items() if is_press_profile(data)}
        folding = {name: data for name, data in legacy.items() if not is_press_profile(data)}
        self._validate_rows(press, folding=False)
        self._validate_rows(folding, folding=True)
        if not folding:
            return press
        rows = self._validate_rows(self._read_rows(self.folding_path), folding=True)
        names = {name.casefold(): name for name in rows}
        for name, data in folding.items():
            existing = names.get(name.casefold())
            if existing is not None and (existing != name or rows[existing] != data):
                raise ValueError(tr("machine_profile_exists"))
            rows[name] = data
        # First make a complete copy of the manual records. If interrupted
        # before the press rewrite, exactly identical records can be retried.
        self._write_rows(self.folding_path, rows)
        self._write_rows(self.press_path, press)
        return press

    def read(self):
        # Only the legacy mixed file requires coordinating the two catalogues.
        # An unrelated corrupt CNC file must not make manual profiles unreadable.
        try:
            legacy = self._read_rows(self.press_path)
        except (ValueError, OSError):
            if not self.folding:
                raise
            legacy = {}
        if any(not is_press_profile(data) for data in legacy.values()):
            legacy = self._migrate(legacy)
        if self.folding:
            return self._validate_rows(self._read_rows(self.folding_path), folding=True)
        return self._validate_rows(legacy, folding=False)

    @staticmethod
    def _write_rows(path, profiles):
        if len(profiles) > _MAX_PROFILES:
            raise ValueError(tr("invalid_configuration"))
        data = json.dumps(dict(version=1, profiles=profiles), ensure_ascii=False,
                          indent=2, allow_nan=False).encode("utf-8")
        if len(data) > _MAX_BYTES:
            raise ValueError(tr("invalid_configuration"))
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = stream.name
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def save(self, name, data, *, overwrite=False):
        _name(name)
        self._validate_rows({name: data}, folding=self.folding)
        rows = self.read()
        existing = next((key for key in rows if key.casefold() == name.casefold()), None)
        if existing is not None:
            if not overwrite:
                raise ValueError(tr("machine_profile_exists"))
            del rows[existing]
        rows[name] = data
        self._write_rows(self.path, rows)

    def delete(self, name):
        rows = self.read()
        del rows[name]
        self._write_rows(self.path, rows)


def apply(panel, name, data):
    """Validate all constraints before changing the current project."""
    from ..ui.program_window import draft_notice
    from ..ui.coin3d_machine import clamps_on_ram
    from ..bcode.stations import _supports
    _name(name)
    if (panel.session is None or panel.timer.isActive() or panel.playing or panel._task_progress_busy
            or getattr(panel, "_manual_selection_enabled", False)
            or getattr(panel, "_staged_dnd_in_progress", False)):
        raise ValueError(tr("mesh_load_a_part_and_stop_the_simulation"))
    if draft_notice(panel):
        raise ValueError(tr("draft_program"))
    clamps, gauge, mode, cycle = resolve(data)
    old = panel.backgauge_model
    positions, surfaces = (old.positions, old.surfaces) if old is not None else ({}, {})
    if gauge is None:
        if positions or surfaces:
            raise ValueError(tr("machine_profile_gauge_conflict"))
    else:
        if positions and gauge.automatic:
            raise ValueError(tr("machine_profile_gauge_conflict"))
        if not gauge.automatic and not positions:
            raise ValueError(tr("machine_profile_gauge_conflict"))
        gauge = replace(gauge, positions=positions, surfaces=surfaces,
                        part_label=panel.session.part_label)
        for bend, pos in positions.items():
            gauge.validate_z_travel(pos, bend)
    steps = panel.session.controller.operation_steps
    meta = dict(getattr(panel, "_program_meta", {}), machine=name)
    check_gauge(gauge, meta, {step.operation_id for step in steps} | {step.bend_id for step in steps})
    updated = dict(panel._operation_overrides)
    clamps_changed = clamps != panel._virtual_clamps()
    if clamps_changed:
        if getattr(panel.tooling_setup, "tool_assembly", None) is not None:
            raise ValueError(tr("machine_profile_pinned_conflict", bend=tr("tooling_ab652d22")))
        machine = getattr(getattr(panel, "_preview_3d", None), "_machine", None)
        width = getattr(machine, "ram_mount_width", 0.0)
        if not width:
            from ..ui.coin3d_machine import mount_width
            width = mount_width(panel.tool_library.library_root)
        effective = clamps_on_ram(clamps, width)
        centres = effective.centres_mm
        if (any(b-a < effective.width_mm - 1e-6 for a, b in zip(centres, centres[1:]))
                or width and any(abs(x) + effective.width_mm / 2 > width / 2 + 1e-6 for x in centres)):
            raise ValueError(tr("machine_profile_clamp_conflict"))
        for op, setup in updated.items():
            bound = getattr(setup, "station_layout", None)
            layout = getattr(bound, "layout", None)
            if layout is None:
                raise ValueError(tr("machine_profile_pinned_conflict", bend=op))
            try:
                if not effective.repositionable and tuple(layout.clamps) != effective.centres_mm:
                    raise ValueError(tr("machine_profile_clamp_conflict"))
                # Validate the existing fixed station against the new mounting
                # constraints; do not look up tools by ID. Portable and local
                # references retain the exact profiles and asset bindings.
                fixed, spans = _supports(layout, effective, width)
                updated[op] = replace(
                    setup, station_layout=replace(bound, config=fixed),
                    tool_assembly=replace(setup.tool_assembly, clamp_spans_xm=spans))
            except (ValueError, OSError, RuntimeError, TypeError) as exc:
                raise ValueError(tr("machine_profile_pinned_conflict", bend=op) + " · " + str(exc)) from exc

    if gauge is not None and gauge.cad_geometry_enabled:
        from ..core.kinematics2d.backgauge_cad_3d import BackgaugeCAD3D
        BackgaugeCAD3D(station_xm_mm=gauge.cad_station_xm_mm,
                       second_station_xm_mm=gauge.cad_second_station_xm_mm).preview_positioned_shapes(100., .75)

    panel._project_clamp_config = clamps
    panel.backgauge_model = gauge
    panel.execution_mode, panel.cycle_config = mode, cycle
    panel.session.controller.speed_deg_per_sec = float(cycle.bend_rate_deg_s)
    panel._program_meta = meta
    panel._operation_overrides = updated
    if clamps_changed:
        panel._auto_plan = None
    panel.press_cycle = None
    panel._machine_pose_fault = None
    panel._ergonomic_loading_cache_key = None
    panel._latest_native_collision = None
    panel._collision_inspection = None
    panel._conditional_bends_status.clear()
    panel._last_manual_sequence_report = None
    panel._virtual_stock_key = None
    panel._compiled_bcode = None
    panel._bcode_seen = None
    panel._operator_dimensions_cache = None
    panel._gauge_projection_cache = None
    # The existing committal path invalidates all operation/mesh/manual checks,
    # regenerates the cycle, updates the viewer and persists through FCStd/B-Code.
    panel._invalidate_mesh_evidence()
    panel._set_operation_setups({})
    if not getattr(panel, "_recovery_error", None):
        panel.status.setText(tr("machine_profile_applied", name=name))


class MachineProfilesCommand:
    """Lazy FreeCAD menu entry, active only for a committed unfold."""
    def GetResources(self):
        from ..icon_theme import icon_path
        return dict(Pixmap=str(icon_path("btn_settings.svg")),
                    MenuText=tr("machine_profiles"), ToolTip=tr("machine_profiles_tip"))

    def IsActive(self):
        from .workspace_commands import _has_loaded_part
        return _has_loaded_part()

    def Activated(self):
        from .workspace_commands import _loaded_workspace
        from .workspace_runtime import _qt
        panel = _loaded_workspace()
        if panel is not None:
            mode=backend(panel).mode
            if mode is None:
                show(panel,_qt()[2])
            else:
                show(panel,_qt()[2],folding_mode=mode)


def profile_dialog(panel, W, catalogue=None, *, folding_mode=None):
    """The same CNC profile manager for both machine families.

    Catalogue edits never change a project until Apply is pressed. Built-in
    and embedded folding snapshots are not deletable catalogue entries.
    """
    folding = folding_mode is not None
    catalogue = catalogue or (folding_mode.catalogue if folding else Catalogue())
    if catalogue.folding != folding:
        raise ValueError(tr("invalid_configuration"))
    dlg = W.QDialog(panel)
    dlg.setObjectName("SMBS_MachineProfiles")
    dlg.setWindowTitle(tr("machine_profiles"))
    layout = W.QVBoxLayout(dlg)
    notice = W.QLabel(tr("folding_dimensions_notice" if folding else "machine_profiles_tip"), dlg)
    notice.setWordWrap(True)
    layout.addWidget(notice)
    active = W.QLabel(dlg)
    active.setWordWrap(True)
    layout.addWidget(active)
    combo = W.QComboBox(dlg)
    combo.setObjectName("SMBS_MachineProfileSelection")
    combo.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(12)
    layout.addWidget(combo)
    buttons = W.QGridLayout()
    save = W.QPushButton(tr("machine_profile_save"), dlg)
    edit = W.QPushButton(tr("machine_profile_edit"), dlg)
    activate = W.QPushButton(tr("apply"), dlg)
    remove = W.QPushButton(tr("machine_profile_delete"), dlg)
    close = W.QPushButton(tr("close"), dlg)
    for index, (button, key) in enumerate(((save,"Save"),(edit,"Edit"),(remove,"Delete"),(close,"Close"))):
        button.setObjectName("SMBS_MachineProfile"+key)
        buttons.addWidget(button, index // 2, index % 2)
    activate.setObjectName("SMBS_MachineProfileApply")
    buttons.addWidget(activate, 2, 0, 1, 2)
    layout.addLayout(buttons)
    choices = []

    def warning(exc):
        W.QMessageBox.warning(dlg, tr("invalid_configuration"), bcode_error_text(exc))

    def current():
        return (folding_mode.display_name() if folding else
                getattr(panel, "_program_meta", {}).get("machine", "OFFLINE"))

    def selected():
        index = combo.currentIndex()
        return choices[index] if 0 <= index < len(choices) else (None,None,None)

    def update_buttons(*_):
        name, data, kind = selected()
        edit.setEnabled(kind == "saved")
        remove.setEnabled(kind == "saved")
        activate.setEnabled(kind in ("saved","reference"))
        if folding and data is not None and kind in ("saved","reference"):
            from ..folding_brake.profile import FoldingProfile
            from ..folding_brake.models.reference import neutral_reference_name
            profile = FoldingProfile.from_record(data)
            activate.setEnabled((folding_mode.name, folding_mode.profile) !=
                                (neutral_reference_name(name,profile),profile))

    def refresh(select=None):
        rows = catalogue.read()
        choices.clear()
        if folding:
            from ..folding_brake.models.reference import REFERENCE_NAME, profile, LEGACY_IDS, neutral_reference_name
            from ..folding_brake.profile import FoldingProfile
            choices.append((REFERENCE_NAME,profile().record(),"reference"))
            for name in sorted(rows,key=str.casefold):
                record = rows[name]
                saved = FoldingProfile.from_record(record)
                if saved.visual_model not in LEGACY_IDS:
                    choices.append((name,record,"saved"))
            if not any((neutral_reference_name(name,FoldingProfile.from_record(data)),
                        FoldingProfile.from_record(data)) == (folding_mode.name,folding_mode.profile)
                       for name,data,_ in choices):
                choices.append((folding_mode.name,folding_mode.profile.record(),"embedded"))
        else:
            choices.extend((name,rows[name],"saved") for name in sorted(rows,key=str.casefold))
        old = combo.blockSignals(True)
        try:
            combo.clear()
            index = -1
            for i,(name,data,kind) in enumerate(choices):
                label = name
                if folding:
                    label = (tr("folding_xws070_reference") if kind=="reference" else
                             neutral_reference_name(name,FoldingProfile.from_record(data)))
                    if kind=="embedded":
                        label = current()+" · "+tr("folding_embedded_profile")
                    elif kind=="saved" and label==REFERENCE_NAME:
                        label = tr("folding_xws070_reference")+" · "+tr("folding_embedded_profile")
                combo.addItem(label)
                if name==select and kind=="saved":
                    index=i
                elif index<0 and folding and (neutral_reference_name(name,FoldingProfile.from_record(data)),
                        FoldingProfile.from_record(data))==(folding_mode.name,folding_mode.profile):
                    index=i
            if index>=0:combo.setCurrentIndex(index)
        finally:
            combo.blockSignals(old)
        active.setText(tr("machine") + current())
        update_buttons()

    def edit_record(data):
        if folding:
            from ..folding_brake.profile_editor import edit_record as editor
            return editor(dlg,W,data)
        return edit_profile(dlg,W,data)

    def save_current():
        name, ok = W.QInputDialog.getText(dlg, tr("machine_profile_save"), tr("name"),
                                         text=selected()[0] or "")
        if not ok:
            return
        try:
            _name(name)
            existing = next((key for key in catalogue.read() if key.casefold() == name.casefold()),None)
            if existing is not None and W.QMessageBox.question(dlg,tr("machine_profiles"),
                    tr("machine_profile_exists"),W.QMessageBox.Yes|W.QMessageBox.No,
                    W.QMessageBox.No)!=W.QMessageBox.Yes:
                return
            result = edit_record(folding_mode.profile.record() if folding else capture(panel))
            if result is not None:
                catalogue.save(name,result,overwrite=existing is not None)
                refresh(name)
        except (ValueError,OSError,RuntimeError,ClampValidatorError) as exc:
            warning(exc)

    def edit_selected():
        name,_,kind=selected()
        if kind!="saved":return
        try:
            result = edit_record(catalogue.read()[name])
            if result is not None:
                catalogue.save(name,result,overwrite=True)
                refresh(name)
        except (ValueError,OSError,RuntimeError,KeyError) as exc:
            warning(exc)

    def apply_selected():
        name,data,kind=selected()
        if kind not in ("saved","reference"):return
        try:
            if kind=="saved":data=catalogue.read()[name]
            if folding:
                from ..ui.program_window import draft_notice
                from ..folding_brake.profile import FoldingProfile
                from ..folding_brake.models.reference import neutral_reference_name
                if (backend(panel).mode is not folding_mode or folding_mode.busy
                        or panel._task_progress_busy or panel._manual_selection_enabled
                        or draft_notice(panel)):
                    raise ValueError(tr("finish_edit"))
                folding_mode.pause(render=False)
                profile=FoldingProfile.from_record(data)
                folding_mode._apply_profile(neutral_reference_name(name,profile),profile)
                folding_mode.diagnostic("PROFILE_CHANGED",profile=profile.record())
            else:
                if (getattr(panel,"_auto_plan",None) is not None
                        and resolve(data)[0]!=panel._virtual_clamps()
                        and W.QMessageBox.question(dlg,tr("machine_profiles"),
                            tr("machine_profile_clear_auto"),W.QMessageBox.Yes|W.QMessageBox.No,
                            W.QMessageBox.No)!=W.QMessageBox.Yes):
                    return
                apply(panel,name,data)
            dlg.accept()
        except (ValueError,OSError,RuntimeError,KeyError,TypeError,ClampValidatorError) as exc:
            warning(exc)

    def delete_selected():
        name,_,kind=selected()
        if kind!="saved":return
        if W.QMessageBox.question(dlg,tr("machine_profiles"),
                tr("machine_profile_delete_confirm",name=name),W.QMessageBox.Yes|W.QMessageBox.No,
                W.QMessageBox.No)!=W.QMessageBox.Yes:return
        try:
            catalogue.delete(name)
            refresh()
        except (OSError,ValueError,KeyError) as exc:
            warning(exc)

    try:
        refresh(folding_mode.name if folding else current())
    except (OSError,ValueError) as exc:
        warning(exc)
        dlg.deleteLater()
        return None
    combo.currentIndexChanged.connect(update_buttons)
    combo.currentTextChanged.connect(combo.setToolTip)
    combo.setToolTip(combo.currentText())
    save.clicked.connect(save_current)
    edit.clicked.connect(edit_selected)
    activate.clicked.connect(apply_selected)
    remove.clicked.connect(delete_selected)
    close.clicked.connect(dlg.reject)
    from ..ui.pressbrake_theme import style_surface
    style_surface(W,dlg,primary=activate)
    return dlg


def show(panel, W, catalogue=None, *, folding_mode=None):
    if folding_mode is not None and (folding_mode.busy or panel._task_progress_busy):
        return
    if folding_mode is not None:
        folding_mode.pause()
    dlg=profile_dialog(panel,W,catalogue,folding_mode=folding_mode)
    if dlg is None:return
    try:
        (getattr(dlg,"exec",None) or dlg.exec_)()
    finally:
        dlg.deleteLater()


def edit_profile(parent, W, data):
    """Edit a detached catalogue record; no writes to the workspace or library."""
    from copy import deepcopy
    data = deepcopy(data)
    dlg = W.QDialog(parent)
    dlg.setObjectName("SMBS_MachineProfileEditor")
    dlg.setWindowTitle(tr("machine_profile_edit"))
    outer = W.QVBoxLayout(dlg)
    tabs = W.QTabWidget(dlg)
    outer.addWidget(tabs)
    fields = []

    def tab(key):
        widget = W.QWidget(tabs)
        form = W.QFormLayout(widget)
        tabs.addTab(widget, tr(key))
        return form

    def add(form, target, key, title, *, optional=False, sequence=False):
        value = target[key]
        if isinstance(value, bool):
            box = W.QCheckBox()
            box.setChecked(value)
            read = box.isChecked
        elif sequence:
            box = W.QLineEdit(", ".join(map(str, value)))
            read = lambda: [float(s.strip()) for s in box.text().split(",") if s.strip()]
        else:
            box = W.QLineEdit("" if value is None else str(value))
            def read():
                value = box.text().strip()
                if optional and not value:
                    return None
                return int(value) if key in {"count", "min_clamps_under_punch"} else float(value)
        form.addRow(tr(title), box)
        fields.append((target, key, read))

    form = tab("virtual_clamps")
    clamps = data["clamps"]["clamps"]
    for key, title in (
            ("width_mm", "clamp_width_along_x_width_mm"), ("height_mm", "height"),
            ("depth_mm", "depth"), ("gap_between_mm", "minimum_clamp_gap_gap_between_mm"),
            ("count", "number_of_clamps"), ("min_clamps_under_punch", "minimum_clamps_under_a_segment"),
            ("repositionable", "movable_clamps")):
        add(form, clamps, key, title)
    add(form, clamps, "positions_mm", "clamp_centers_x_mm", sequence=True)
    chain = data["clamps"]["punch_chain"]
    for key, title in (("end_overhang_ratio", "overhang_ratio"),
                       ("joint_tolerance_mm", "joint_tolerance_joint_tolerance_mm"),
                       ("joints_must_be_on_clamps", "joints_must_rest_on_clamps"),
                       ("no_gaps_between_punches", "no_gaps_between_punch_sections")):
        add(form, chain, key, title)
    form = tab("backgauge")
    enabled = W.QCheckBox()
    enabled.setChecked(data["gauge"] is not None)
    form.addRow(tr("show_moving_backgauge_fcstd_model"), enabled)
    gauge = data["gauge"] or BackgaugeModel2D(10., 10., {}, automatic=True).to_dict()
    for key, title in (
            ("automatic", "automatic_account_for_formed_geometry_and_thickness"),
            ("cad_geometry_enabled", "use_only_the_backgauge_fcstd_model"),
            ("width_s_mm", "reference_width_s_center_position"),
            ("height_z_mm", "reference_height_z_without_geometry"),
            ("edge_clearance_mm", "gap_to_part_edge"),
            ("initial_feed_preview_mm", "initial_sheet_feed_preview"),
            ("z_min_mm", "gauge_z_min"), ("z_max_mm", "gauge_z_max"),
            ("cad_station_xm_mm", "backgauge_station_on_x"),
            ("fixed_spacing_mm", "machine_profile_finger_spacing")):
        add(form, gauge, key, title)
    add(form, gauge, "cad_second_station_xm_mm", "second_backgauge_on_x", optional=True)
    form = tab("full_cycle")
    cycle = data["cycle"]
    mode = W.QComboBox()
    mode.addItem(tr("bend_only"), "BEND_ONLY")
    mode.addItem(tr("full_cycle"), "FULL_CYCLE")
    mode.setCurrentIndex(mode.findData(cycle["execution_mode"]))
    form.addRow(tr("simulation"), mode)
    for key, title in (
            ("bend_rate_deg_s", "bend_rate_s"), ("approach_speed_mm_s", "approach_speed_mm_s"),
            ("retract_speed_mm_s", "retract_speed_mm_s"), ("initial_clearance_mm", "initial_clearance_mm"),
            ("preview_stroke_mm", "preview_stroke_mm"), ("bottom_dwell_s", "bottom_dwell_s")):
        add(form, cycle, key, title)
    add(form, cycle, "bend_duration_s", "machine_profile_bend_duration", optional=True)
    result = []
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
    outer.addWidget(buttons)

    def commit():
        try:
            for target, key, read in fields:
                if target is gauge and not enabled.isChecked():
                    continue
                target[key] = read()
            data["gauge"] = gauge if enabled.isChecked() else None
            cycle["execution_mode"] = mode.currentData()
            resolve(data)
        except (ValueError, TypeError) as exc:
            W.QMessageBox.warning(dlg, tr("invalid_configuration"), bcode_error_text(exc))
            return
        result.append(data)
        dlg.accept()
    buttons.accepted.connect(commit)
    buttons.rejected.connect(dlg.reject)
    from ..ui.pressbrake_theme import style_surface
    style_surface(W, dlg)
    try:
        (getattr(dlg, "exec", None) or dlg.exec_)()
    finally:
        dlg.deleteLater()
    return result[0] if result else None
