"""Select, import and align press brake tools in the workspace."""
from __future__ import annotations

from pathlib import Path

from ..core.kinematics2d.tooling_25d import (
    ToolKind, ToolProfile, ToolingError, ValidationStatus,
    import_tool_from_dxf, import_tool_from_step,
)
from ..ui.localization import tr


def tool_selection_mixin(QtWidgets, _warn):
    class ToolSelection:
        def _auto_select_default_tooling(self):
            """Select available local tools; an empty library is supported."""
            if self.tooling_setup.punch is not None and self.tooling_setup.die is not None:
                return
            try:
                tools = sorted(self.tool_library.list_tools(), key=lambda tool: tool.tool_id)
                if self.tooling_setup.punch is None:
                    for t in tools:
                        if t.kind == ToolKind.PUNCH and t.validation_status != ValidationStatus.INVALID:
                            self.tooling_setup.select_punch(t)
                            break
                if self.tooling_setup.die is None:
                    for t in tools:
                        if t.kind == ToolKind.DIE and t.validation_status != ValidationStatus.INVALID:
                            self.tooling_setup.select_die(t)
                            break
                self._update_tooling_status_label()
            except Exception as exc:
                _warn(f"Failed to auto-select tooling: {exc}")

        def _refresh_tooling_combos(self):
            try:
                punches = self.tool_library.list_tools(ToolKind.PUNCH)
                dies = self.tool_library.list_tools(ToolKind.DIE)
            except Exception as exc:
                _warn(f"Failed to scan tool library: {exc}")
                punches, dies = (), ()

            cur_p = self.tooling_setup.punch.tool_id if self.tooling_setup.punch else None
            cur_d = self.tooling_setup.die.tool_id if self.tooling_setup.die else None

            self.select_punch_combo.blockSignals(True)
            self.select_punch_combo.clear()
            self.select_punch_combo.addItem(tr("none_selected_cb3ce06b"), None)
            for idx, p in enumerate(punches, 1):
                self.select_punch_combo.addItem(f"{p.name} ({p.validation_status.value})", p.tool_id)
                if cur_p == p.tool_id:
                    self.select_punch_combo.setCurrentIndex(idx)
            self.select_punch_combo.blockSignals(False)

            self.select_die_combo.blockSignals(True)
            self.select_die_combo.clear()
            self.select_die_combo.addItem(tr("none_selected_3435e2d6"), None)
            for idx, d in enumerate(dies, 1):
                self.select_die_combo.addItem(f"{d.name} ({d.validation_status.value})", d.tool_id)
                if cur_d == d.tool_id:
                    self.select_die_combo.setCurrentIndex(idx)
            self.select_die_combo.blockSignals(False)

        def _sync_tooling_to_active_bend(self):
            """Re-align static tooling to the active bend line if already aligned."""
            if self.session is None:
                return
            bend_len = self._active_bend_length_mm()
            if hasattr(self.tooling_setup, "set_match_active_bend_length"):
                self.tooling_setup.set_match_active_bend_length(
                    bool(getattr(self.tooling_setup, "match_active_bend_length", False)), bend_len
                )
            if self.press_cycle is not None and hasattr(self.press_cycle, "on_tooling_changed"):
                self.press_cycle.on_tooling_changed()
            elif (getattr(self.tooling_setup, "punch", None) is not None or getattr(self.tooling_setup, "die", None) is not None) and hasattr(self.session, "cross_section"):
                try:
                    self.tooling_setup.align_to_cross_section(
                        self.session.cross_section(segments=16),
                        clearance_mm=self.cycle_config.initial_clearance_mm,
                        bend_id=self.session.active_bend_id,
                    )
                except ToolingError as exc:
                    _warn(f"Tooling alignment warning for bend {self.session.active_bend_id}: {exc}")
            self._update_tooling_status_label()

        def select_punch(self, punch: ToolProfile | None):
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._clear_manual_check_feedback()
            try:
                self.tooling_setup.select_punch(punch)
                if self.tooling_setup.tool_assembly is None:
                    self.tooling_setup.set_match_active_bend_length(True, self._active_bend_length_mm())
            except ToolingError as exc:
                self.status.setText(str(exc))
                return
            self._close_tool_assembly_report()
            if self.session is not None and (
                self.tooling_setup.punch is not None or self.tooling_setup.die is not None
            ):
                try:
                    self.tooling_setup.align_to_cross_section(
                        self.session.cross_section(segments=16),
                        clearance_mm=self.cycle_config.initial_clearance_mm,
                        bend_id=self.session.active_bend_id,
                    )
                except ToolingError as exc:
                    self.status.setText(str(exc))
            if self.press_cycle is not None:
                self.press_cycle.on_tooling_changed()
            self._refresh_tooling_combos()
            self._update_tooling_status_label()
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def select_die(self, die: ToolProfile | None):
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._clear_manual_check_feedback()
            try:
                self.tooling_setup.select_die(die)
                if self.tooling_setup.tool_assembly is None:
                    self.tooling_setup.set_match_active_bend_length(True, self._active_bend_length_mm())
            except ToolingError as exc:
                self.status.setText(str(exc))
                return
            self._close_tool_assembly_report()
            if self.session is not None and (
                self.tooling_setup.punch is not None or self.tooling_setup.die is not None
            ):
                try:
                    self.tooling_setup.align_to_cross_section(
                        self.session.cross_section(segments=16),
                        clearance_mm=self.cycle_config.initial_clearance_mm,
                        bend_id=self.session.active_bend_id,
                    )
                except ToolingError as exc:
                    self.status.setText(str(exc))
            if self.press_cycle is not None:
                self.press_cycle.on_tooling_changed()
            self._refresh_tooling_combos()
            self._update_tooling_status_label()
            self.draw()
            if self.session is not None:
                self._update_operations_visual_state()
            self._refresh_flange_warning(notify=True)
            # Camera stays fixed; use the explicit Fit control to reframe.

        def _on_punch_combo_changed(self, _index: int):
            self.select_punch_from_combo()

        def _on_die_combo_changed(self, _index: int):
            self.select_die_from_combo()

        def select_punch_from_combo(self):
            tid = self.select_punch_combo.currentData()
            if not tid:
                self.select_punch(None)
                return
            try:
                prof = self.tool_library.load_tool(str(tid), ToolKind.PUNCH)
                self.select_punch(prof)
            except ToolingError as exc:
                self.status.setText(str(exc))

        def select_die_from_combo(self):
            tid = self.select_die_combo.currentData()
            if not tid:
                self.select_die(None)
                return
            try:
                prof = self.tool_library.load_tool(str(tid), ToolKind.DIE)
                self.select_die(prof)
            except ToolingError as exc:
                self.status.setText(str(exc))

        def align_tooling(self):
            try:
                sec = self.session.cross_section(segments=16) if self.session is not None else None
                bend_id = self.session.active_bend_id if self.session is not None else None
                self.tooling_setup.align_to_cross_section(
                    sec,
                    clearance_mm=self.cycle_config.initial_clearance_mm,
                    bend_id=bend_id,
                )
            except ToolingError as exc:
                self.status.setText(str(exc))
                return
            if self.press_cycle is not None:
                self.press_cycle.on_tooling_changed()
            self._update_tooling_status_label()
            self.status.setText(
                tr("tooling_aligned_with_bend_line_punch_clearance_mm").format(
                    self.tooling_setup.aligned_bend_id or "0.0",
                    self.tooling_setup.punch_clearance_mm,
                )
            )
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def reset_tooling_position(self):
            self.tooling_setup.reset_position()
            self._update_tooling_status_label()
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def toggle_tooling_visibility(self):
            self.tooling_setup.visible = not self.tooling_setup.visible
            self._update_tooling_status_label()
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def import_tool_file(
            self,
            file_path: str | Path,
            kind: ToolKind,
            name: str | None = None,
            save_to_library: bool = True,
            select_after_import: bool = True,
        ) -> ToolProfile:
            path = Path(file_path)
            ext = path.suffix.lower()
            if ext == ".dxf":
                prof = import_tool_from_dxf(path, kind=kind, name=name)
            elif ext in (".step", ".stp"):
                prof = import_tool_from_step(path, kind=kind, name=name)
            elif ext == ".fcstd":
                prof = self.tool_library._load_legacy_fcstd_tool(path, kind=kind)
                if name:
                    prof.name = name
            else:
                raise ToolingError(f"Unsupported tool file extension: {ext}")

            if save_to_library:
                self.tool_library.save_tool(prof, overwrite=True)
            self._refresh_tooling_combos()
            if select_after_import:
                if kind == ToolKind.PUNCH:
                    self.select_punch(prof)
                else:
                    self.select_die(prof)
            return prof

        def import_punch_dialog(self):
            self._run_import_dialog(ToolKind.PUNCH)

        def import_die_dialog(self):
            self._run_import_dialog(ToolKind.DIE)

        def _run_import_dialog(self, kind: ToolKind):
            label = tr("punch_punch") if kind == ToolKind.PUNCH else tr("die_die")
            file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                tr("import_profile_28fb1a0a", label=label),
                str(self.tool_library.library_root),
                "Tool Files (*.dxf *.DXF *.step *.STEP *.stp *.STP *.FCStd);;All Files (*)",
            )
            if not file_path:
                return
            default_name = Path(file_path).stem
            name, ok = QtWidgets.QInputDialog.getText(
                self,
                tr("name_for", label=label),
                tr("enter_a_name_for_the_library_tool"),
                text=default_name,
            )
            if not ok:
                return
            try:
                prof = self.import_tool_file(
                    file_path,
                    kind=kind,
                    name=name.strip() or default_name,
                    save_to_library=True,
                    select_after_import=True,
                )
                self.status.setText(
                    tr("tool_imported_and_saved",
                       name=prof.name, kind=prof.kind.value, status=prof.validation_status.value)
                )
            except Exception as exc:
                msg = tr("tool_import_failed", error=exc)
                _warn(msg)
                self.status.setText(msg)

        def open_full_tooling_library(self):
            """Open the single canonical library with segment inventory."""
            from freecad.bendseq.core.geometry_backend.io.tooling_library import (
                ToolingLibrary,
            )
            from freecad.bendseq.ui.tooling_panel import ToolingPanel
            try:
                library = ToolingLibrary(self.tool_library.library_root)
                panel = ToolingPanel(library, parent=self)
                try:
                    (getattr(panel, "exec", None) or panel.exec_)()
                finally:
                    panel.deleteLater()
                    self._refresh_tooling_combos()
            except Exception as exc:
                QtWidgets.QMessageBox.warning(
                    self, tr("tooling_library"), str(exc)
                )

    return ToolSelection
