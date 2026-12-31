"""Select and align press brake tools from the canonical library."""
from __future__ import annotations


from ..core.kinematics2d.tooling_25d import (
    ToolKind,
    ToolProfile,
    ToolingError,
    ValidationStatus,
)
from ..ui.localization import tr, tr_message


def _validation_label(status):
    return tr("verified" if status == ValidationStatus.GEOMETRY_VERIFIED else status.value.lower())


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
                self.select_punch_combo.addItem(f"{p.name} ({_validation_label(p.validation_status)})", p.tool_id)
                if cur_p == p.tool_id:
                    self.select_punch_combo.setCurrentIndex(idx)
            self.select_punch_combo.blockSignals(False)

            self.select_die_combo.blockSignals(True)
            self.select_die_combo.clear()
            self.select_die_combo.addItem(tr("none_selected_3435e2d6"), None)
            for idx, d in enumerate(dies, 1):
                self.select_die_combo.addItem(f"{d.name} ({_validation_label(d.validation_status)})", d.tool_id)
                if cur_d == d.tool_id:
                    self.select_die_combo.setCurrentIndex(idx)
            self.select_die_combo.blockSignals(False)

        def _sync_tooling_to_active_bend(self):
            """Re-align static tooling to the active bend line if already aligned."""
            if self.session is None or vars(self).get("_folding_mode") is not None:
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
                    self._align_selected_tools()
                except ToolingError as exc:
                    _warn(f"Tooling alignment warning for bend {self.session.active_bend_id}: {exc}")
            self._update_tooling_status_label()

        def _align_selected_tools(self):
            self.tooling_setup.align_to_cross_section(
                self.session.cross_section(segments=16),
                clearance_mm=self.cycle_config.initial_clearance_mm,
                bend_id=self.session.active_bend_id,
            )

        def _select_profile(self, select, profile):
            """Clear stale checks first. Refresh the cycle only if selection succeeds."""
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._clear_manual_check_feedback()
            try:
                select(profile)
                if self.tooling_setup.tool_assembly is None:
                    self.tooling_setup.set_match_active_bend_length(True, self._active_bend_length_mm())
            except ToolingError as exc:
                self.status.setText(tr_message(exc))
                return False
            self._close_tool_assembly_report()
            if self.session is not None and (
                self.tooling_setup.punch is not None or self.tooling_setup.die is not None
            ):
                try:
                    self._align_selected_tools()
                except ToolingError as exc:
                    self.status.setText(tr_message(exc))
            if self.press_cycle is not None:
                self.press_cycle.on_tooling_changed()
            self._refresh_tooling_combos()
            self._update_tooling_status_label()
            self.draw()
            return True

        def select_punch(self, punch: ToolProfile | None):
            self._select_profile(self.tooling_setup.select_punch, punch)

        def select_die(self, die: ToolProfile | None):
            if not self._select_profile(self.tooling_setup.select_die, die):
                return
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
                prof = self.tool_library.load_tool(str(tid), ToolKind.PUNCH, use_cache=False)
                self.select_punch(prof)
            except ToolingError as exc:
                self.status.setText(tr_message(exc))

        def select_die_from_combo(self):
            tid = self.select_die_combo.currentData()
            if not tid:
                self.select_die(None)
                return
            try:
                prof = self.tool_library.load_tool(str(tid), ToolKind.DIE, use_cache=False)
                self.select_die(prof)
            except ToolingError as exc:
                self.status.setText(tr_message(exc))

        def open_full_tooling_library(self):
            """Open the single canonical library with segment inventory."""
            folding = vars(self).get("_folding_mode")
            if folding is not None:
                return folding.open_library()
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
                    self, tr("tooling_library"), tr_message(exc)
                )

    return ToolSelection
