"""Operation table presentation and row actions."""
from ..commands.machine_backend import machine_action
from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from ..core.kinematics2d.staged_orientation import reverse_axis_for_operation
from .localization import evidence_label, tr
from .operation_dimensions import planned_dimensions


def operation_table_mixin(QtCore, QtWidgets, set_action_icon, orientation_column, gui=None):
    class ToolingButton(QtWidgets.QToolButton):
        def fit_caption(self):
            # Never display a truncated punch rotation such as "18…".
            caption = self.fontMetrics().horizontalAdvance(self.text()) + 8
            if not self.text() or self.width() < caption:
                style = QtCore.Qt.ToolButtonIconOnly
            elif self.width() < caption + self.iconSize().width() + 6:
                style = QtCore.Qt.ToolButtonTextOnly
            else:
                style = QtCore.Qt.ToolButtonTextBesideIcon
            self.setToolButtonStyle(style)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.fit_caption()

    class OperationTable:
        def _prebend_button_clicked(self, _checked=False):
            self._edit_prebend_dialog(self.sender().property("bendId"))

        def _operation_tool_button_clicked(self, _checked=False):
            self._edit_operation_tooling(self.sender().property("operationId"))

        def _format_operation_row(self, idx: int, b, operation_tools, flange_checks, dimensions=None):
            cur = self.session.fold_state.angles[b.bend_id]
            done = self.session.controller.is_bend_completed(b.bend_id)
            is_active = (idx - 1) == self.session.active_bend_index
            if done:
                status_str = tr("completed")
            elif is_active:
                status_str = tr("active_bend")
            else:
                status_str = tr("waiting")
            if b.bend_id in self._conditional_bends_status:
                status_str += " [" + tr("conditional") + "]"
            if b.bend_id in self._manual_3d_verdicts:
                status_str += " [3D:{}]".format(
                    evidence_label(self._manual_3d_verdicts[b.bend_id])
                )
            retract_status = self._manual_retract_verdicts.get(b.bend_id)
            retract_label = {
                "SAMPLED_CLEAR": tr("passed"),
                "CONDITIONAL": tr("conditional"),
                "COLLISION": tr("collision"),
                "NOT_EVALUATED": tr("not_run"),
                "UNVERIFIED": tr("not_checked"),
            }.get(retract_status, "—")
            op = self.session.controller.operation_at(idx - 1)
            flange_warning = self._flange_die_warning(
                b.bend_id, operation_tools.get(op.operation_id, self.tooling_setup), flange_checks)
            flat_mm = self.session.local_bend_dimensions_mm.get(b.bend_id)
            stop_text = dimensions.gauge.table_value() if dimensions is not None else "—"
            gauge_note = dimensions.gauge_note() if dimensions is not None else ""
            if self.session.controller.has_stages:
                done = (idx <= self.session.controller.completed_step_count)
                if done:
                    cur = op.target_angle_deg
                elif not is_active:
                    cur = self.session.controller.operation_start_deg(idx - 1)
                status_str = (
                    tr("stage_complete") if done else (tr("active_stage") if is_active else tr("waiting"))
                ) + " [" + tr("unverified_5f496335") + "]"
            if gauge_note:
                status_str += " · " + gauge_note
            if flange_warning:
                status_str += " · " + flange_warning
            step_name = {
                "PREBEND": tr("prebend_a2eedeaa"), "FINISH": tr("finish_bend_34eca2bf"), "SINGLE": tr("normal"),
            }[op.kind]
            return (
                str(idx),
                (f"{op.operation_id} · {step_name} {op.target_angle_deg:+.2f}°"
                 if op.kind != "SINGLE" else
                 f"{op.operation_id} · {step_name} ({b.fixed_panel} → {b.moving_panel})"),
                "",  # 180° uses the native Qt check indicator.
                "{:+.1f}°".format(b.angle_deg),
                "{:+.1f}°".format(cur),
                "{:.2f}".format(flat_mm) if flat_mm is not None else "—",
                stop_text,
                status_str,
                retract_label,
                "",
            ), gauge_note or flange_warning

        def _populate_operations_fast(self):
            """Reuse normal editable table without native gauge previews.

            _fast_apply_skip_table_gauge is held by the caller while this
            executes. With every FAST orientation pinned, the orientation
            lookup does not invoke CAD ergonomic loading previews either.
            """
            if not self._playback_alive():
                return
            self._populate_operations()

        def _populate_operations(self):
            if (not self._playback_alive()
                    or not self._qt_is_valid(self.operations)):
                return
            signals_were_blocked = self.operations.blockSignals(True)
            try:
                self.operations.clear()
                if self.session is not None:
                    for _bend in self.session.ordered_bends:
                        self.operations.addTopLevelItem(QtWidgets.QTreeWidgetItem())
                    self._update_operations_visual_state()
                    if self._playback_alive() and self._qt_is_valid(self.operations):
                        self.operations.setDragEnabled(
                            not self._manual_selection_enabled
                        )
            finally:
                if self._qt_is_valid(self.operations):
                    self.operations.blockSignals(signals_were_blocked)

        @machine_action
        def _update_operations_visual_state(self):
            if (self.session is None or self._closing
                    or self._staged_dnd_in_progress):
                return
            # Picking lines only changes the order. Recalculate derived
            # machine positions when the user finishes editing.
            orientations = (
                self._effective_operation_orientation_map()
                if self.session.controller.has_stages else
                self._manual_orientation_overrides
                if self._manual_selection_enabled else
                self._effective_loading_orientation_map()
            )
            if not self._qt_is_valid(self) or not self._qt_is_valid(self.operations):
                return
            signals_were_blocked = self.operations.blockSignals(True)
            try:
                count = self.operations.topLevelItemCount()
                operation_tools = self._operation_tools()
                from .operation_checks import badge
                checks = getattr(self, "_operation_checks", {})
                current = getattr(self, "_current_mesh_evidence", None)
                if current is not None:
                    if (checks or getattr(self, "_mesh_collision_hits", ())) and not current(throttle=bool(getattr(self, "playing", False))):
                        self._invalidate_mesh_evidence()
                        checks = {}
                elif checks and (self._mesh_collision_identity is None
                                 or self._check_order != tuple(self.session.bend_order)
                                 or self._check_gauge is not self.backgauge_model
                                 or (not self._manual_selection_enabled
                                     and self._mesh_collision_identity != self._mesh_preview_identity())):
                    self._operation_checks = checks = {}
                icons = self.__dict__.setdefault("_operation_icons", {})
                flange_checks = {}
                dimensions = {}
                # During order editing avoid any derived geometry work. A
                # completed order uses the same start/target poses as the PDF.
                if not (self._manual_selection_enabled or getattr(self, "_fast_apply_skip_table_gauge", False)):
                    resolved = getattr(self, "_station_tools", self._operation_tools)()
                    dimensions = planned_dimensions(self, orientations, resolved)
                from ..commands.operation_state import locks
                protected = locks(self)
                for idx, bend in enumerate(self.session.ordered_bends[:count], 1):
                    item = self.operations.topLevelItem(idx - 1)
                    bend_id = bend.bend_id
                    # Never let a drop turn an operation into a hidden child.
                    if item.flags() & QtCore.Qt.ItemIsDropEnabled:
                        item.setFlags(item.flags() & ~QtCore.Qt.ItemIsDropEnabled)
                    item.setData(0, QtCore.Qt.UserRole, bend_id)
                    op = self.session.controller.operation_at(idx - 1)
                    item.setData(0, int(QtCore.Qt.UserRole) + 1, op.operation_id)
                    dimension = dimensions.get(op.operation_id)
                    cols, warning = self._format_operation_row(idx, bend, operation_tools, flange_checks, dimension)
                    # Calculating machine gauge envelopes can be slow.
                    # The FreeCAD Tasks root may be destroyed meanwhile,
                    # including on macOS Qt6 OverlayManager callbacks.
                    if (not self._playback_alive()
                            or not self._qt_is_valid(self.operations)):
                        _desktop_debug_event(
                            "OPERATIONS_REFRESH_ABORTED", index=idx,
                            reason="host_destroyed_during_row_format",
                        )
                        return
                    for col, label in enumerate(cols):
                        item.setText(col, label)
                    length = dimension.outside_mm if dimension is not None else None
                    value = "—" if length is None else f"{length:.2f}"
                    item.setText(11, value)
                    setup = operation_tools.get(op.operation_id, self.tooling_setup)
                    item.setText(12, getattr(setup.punch, "name", "") or "—")
                    item.setText(13, getattr(setup.die, "name", "") or "—")
                    if op.operation_id in protected:
                        item.setText(1,"🔒 " + cols[1])
                    item.setToolTip(5, f"F · {tr('flat_flange_mm')}  {cols[5]}\n"
                                       f"L · {tr('pdf_outside')}  {value} {tr('unit_mm')}")
                    item.setCheckState(
                        orientation_column,
                        QtCore.Qt.Checked
                        if reverse_axis_for_operation(
                            orientations, bend_id, op.operation_id
                        ) else QtCore.Qt.Unchecked,
                    )
                    tooltip = tr("checked_rotate_the_blank_180_unchecked_0")
                    if self.session.controller.has_stages:
                        tooltip += tr("this_setting_applies_only_to_operation_not_to_every", operation=op.operation_id, bend=bend_id)
                    if (
                        (op.operation_id != bend_id and
                         op.operation_id in self._manual_operation_orientation_overrides)
                        or (op.operation_id == bend_id and
                            bend_id in self._manual_orientation_overrides)
                    ):
                        tooltip += (
                            "\n" + (
                                tr("position_suggested_by_fast_unverified")
                                if op.operation_id in self._fast_advisory_orientation_keys
                                else tr("position_set_manually")
                            ) + tr("right_click_restores_automatic_selection")
                        )
                    item.setToolTip(
                        orientation_column, tooltip,
                    )
                    state, note = checks.get(op.operation_id, ("idle", tr("not_checked")))
                    path = getattr(self,"_path_results",{}).get(op.operation_id)
                    if path and path.worst and op.operation_id in checks:
                        item.setText(7,cols[7]+" · "+path.summary())
                    if state == "clear" and warning:
                        state, note = "warning", note + "\n" + warning
                    if gui is not None:
                        if state not in icons:
                            icons[state] = badge(gui, QtCore, state)
                        item.setIcon(1, icons[state])
                    item.setToolTip(7, note + "\n" + cols[7])
                    item.setToolTip(8, cols[8])
                    header = self.operations.headerItem()
                    item.setToolTip(
                        1, note + "\n" + " | ".join(
                            f"{header.toolTip(col) or header.text(col)}: {label}"
                            for col, label in enumerate(cols) if label
                        ),
                    )
                    tool_btn = self.operations.itemWidget(item, 10)
                    if tool_btn is None:
                        tool_btn = ToolingButton(self.operations)
                        tool_btn.setObjectName("SMBS_OperationTooling")
                        set_action_icon(tool_btn, "btn_tooling.svg", compact=True)
                        tool_btn.clicked.connect(self._operation_tool_button_clicked)
                        self.operations.setItemWidget(item, 10, tool_btn)
                    tool_btn.setProperty("operationId", op.operation_id)
                    fixed = self._operation_overrides.get(op.operation_id)
                    label = f"{op.operation_id} · {tr('punch')} / {tr('die')}"
                    assigned = operation_tools.get(op.operation_id)
                    angle = ""
                    if assigned and assigned.punch and assigned.die:
                        from ..core.kinematics2d.punch_orientation import punch_label, punch_angle
                        station = getattr(assigned, "station_layout", None)
                        if station:
                            label += f" · {station.layout.name} · X₀ = {station.layout.origin:+g} mm"
                        label += f" · {punch_label(assigned.punch)} / {assigned.die.name}"
                        if assigned.active_bend_length_mm is not None:
                            label += f" · {assigned.active_bend_length_mm:g} mm"
                        angle = f"{punch_angle(assigned.punch)}°"
                    hint = label
                    if assigned and assigned.punch and assigned.die:
                        from html import escape
                        from .tool_segment_display import segment_strip
                        hint = escape(label)
                        palette = getattr(getattr(self, "_preview_3d", None), "_palette", None)
                        parts = getattr(assigned, "virtual_segments", ())
                        for i, kind in enumerate(("punch", "die")):
                            sizes = ([row[0] for row in parts[i]] if parts else
                                     [b-a for a,b in getattr(assigned, kind + "_section_spans_xm", ())])
                            if sizes:
                                text = " + ".join(f"{size:g}" for size in sizes)
                                hint += f"<br>{escape(tr(kind))} · {segment_strip(kind, text, palette)} {tr('unit_mm')}"
                        hint = "<html>" + hint + "</html>"
                    tool_btn.setToolTip(hint)
                    tool_btn.setAccessibleName(label)
                    if fixed and (fixed.punch is None or fixed.die is None):
                        tool_btn.setText("⚠")
                        tool_btn.setToolTip(tr("select_a_punch_and_die_first"))
                    else:
                        tool_btn.setText(("✓ " if fixed else "") + angle)
                    tool_btn.fit_caption()
                    self._bind_prebend_actions(item, op)
                if 0 <= self.session.active_bend_index < count:
                    active = self.operations.topLevelItem(self.session.active_bend_index)
                    if self.operations.currentItem() is not active and len(self.operations.selectedItems())<2:
                        self.operations.setCurrentItem(active)
            finally:
                if self._qt_is_valid(self.operations):
                    self.operations.blockSignals(signals_were_blocked)

        def _bind_prebend_actions(self, item, op):
            bend_id = op.bend_id
            previous = self.operations.itemWidget(item, 9)
            # Rows can survive a reorder. Never keep callbacks for another step.
            key = (bend_id, op.operation_id, op.kind)
            if previous is not None and getattr(previous, "_bound_step", None) != key:
                self.operations.removeItemWidget(item, 9)
            if self.operations.itemWidget(item, 9) is None:
                if op.kind == "PREBEND":
                    # Quick action next to Edit, plus the prominent
                    # deletion button inside the editing dialog.
                    controls = QtWidgets.QWidget(self.operations)
                    controls.setObjectName("SMBS_PreBendRowActions")
                    actions = QtWidgets.QHBoxLayout(controls)
                    actions.setContentsMargins(0, 0, 0, 0)
                    actions.setSpacing(3)
                    edit_btn = QtWidgets.QToolButton(controls)
                    edit_btn.setText(tr("edit"))
                    set_action_icon(edit_btn, "btn_prebend_edit.svg", compact=True)
                    edit_btn.setToolTip(
                        tr("edit_prebend") + op.operation_id
                    )
                    edit_btn.clicked.connect(
                        lambda _checked=False, bid=bend_id, oid=op.operation_id:
                        self._edit_prebend_dialog(bid, oid)
                    )
                    delete_btn = QtWidgets.QToolButton(controls)
                    delete_btn.setText("×")
                    set_action_icon(delete_btn, "btn_prebend_delete.svg", compact=True)
                    delete_btn.setObjectName("SMBS_DeletePrebendRow")
                    delete_btn.setToolTip(tr("remove_prebend") + " " + op.operation_id)
                    delete_btn.clicked.connect(
                        lambda _checked=False, bid=bend_id, oid=op.operation_id:
                        QtCore.QTimer.singleShot(
                            0, lambda: self._remove_prebend(bid, operation_id=oid)
                        )
                    )
                    actions.addWidget(edit_btn)
                    actions.addWidget(delete_btn)
                    self.operations.setItemWidget(item, 9, controls)
                else:
                    add_btn = QtWidgets.QToolButton(self.operations)
                    add_btn.setText("+")
                    set_action_icon(add_btn, "btn_prebend_add.svg", compact=True)
                    add_btn.clicked.connect(self._prebend_button_clicked)
                    self.operations.setItemWidget(item, 9, add_btn)
            action = self.operations.itemWidget(item, 9)
            if isinstance(action, QtWidgets.QToolButton):
                action.setProperty("bendId", bend_id)
                action.setToolTip(tr("add_or_edit_intermediate_bend_angle") + bend_id)
            action._bound_step = key
            return action

        def _flange_die_warning(self, bend_id, setup=None, checks=None):
            from freecad.bendseq.core.kinematics2d.flange_die_check import assess_flanges
            if setup is None:
                setup = self._operation_tools().get(bend_id, self.tooling_setup)
            if checks is None:
                checks = {}
            key = id(setup.die)
            if key not in checks:
                check = assess_flanges(self.session, setup.die)
                checks[key] = check, dict(check["short_bends"])
            check, short = checks[key]
            if bend_id in check["unknown_bends"]:
                return tr("flange_dimensions_unknown", bends=bend_id)
            if bend_id in short:
                return tr("flange_below_die_opening", bend=bend_id, flange=short[bend_id],
                          opening=check["opening_mm"], minimum=check["nominal_min_flange_mm"])
            return ""

    return OperationTable
