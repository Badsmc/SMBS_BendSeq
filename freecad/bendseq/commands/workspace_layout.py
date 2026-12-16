"""Workspace layout, settings and icons."""
from __future__ import annotations

from freecad.bendseq.feature_flags import is_fast_search_enabled
from freecad.bendseq.ui.native_preferences import NativePreferences
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.icon_theme import icon_path as _smbs_icon_path
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import is_debug_log_enabled


def workspace_layout_mixin(Canvas, QtCore, QtGui, show_workspace_controls):
    class WorkspaceLayout:
        def _install_workspace_layout(self, root, QtCore, QtWidgets):
            """Rearrange existing controls without rebuilding the simulation engine.

                Preserve all initialized widgets, signals, scene and the single QTimer.
                """
            # The existing constructor builds these items in a known order.
            entries = [root.takeAt(0) for _ in range(root.count())]
            if len(entries) != 10:
                raise RuntimeError(
                    "Unexpected PressBrakeSim layout: {} items".format(len(entries))
                )

            def insert(layout, item, stretch=0):
                widget = item.widget()
                if widget is not None:
                    layout.addWidget(widget, stretch)
                elif item.layout() is not None:
                    nested = item.layout()
                    # QLayout taken out of the original root still has an
                    # QObject parent in some Qt/PySide versions.
                    nested.setParent(None)
                    layout.addLayout(nested, stretch)

            # MDI contains only the heading and CAD views.
            # The original status QLabel is reparented into FreeCAD Tasks.
            insert(root, entries[0])
            self._task_progress_busy = False
            self.task_progress = QtWidgets.QProgressBar(self)
            self.task_progress.setObjectName("SMBS_TaskProgress")
            self.task_progress.setTextVisible(False)
            self.task_progress.setFixedHeight(max(5, self.fontMetrics().height() // 3))
            self.task_progress.setStyleSheet(
                "QProgressBar {background: palette(midlight); border: none; border-radius: 2px;}"
                "QProgressBar::chunk {background: palette(highlight); border-radius: 2px;}"
            )
            self.task_progress.setRange(0, 100)
            self.task_progress.setValue(0)
            self._task_status_chip = QtWidgets.QLabel(tr("ready"), self)
            self._task_status_chip.setObjectName("SMBS_StatusChip")
            self._task_status_chip.setWordWrap(True)
            self._task_status_chip.setProperty("state", "ready")
            self._task_status_chip.setStyleSheet(
                "QLabel#SMBS_StatusChip {padding: 3px 7px; border-radius: 6px;"
                "border: 1px solid palette(mid);}"
                'QLabel#SMBS_StatusChip[state="running"] {border: 1px solid palette(highlight);}'
                'QLabel#SMBS_StatusChip[state="warning"], QLabel#SMBS_StatusChip[state="unverified"]'
                ' {border: 1px solid #d99014;}'
                'QLabel#SMBS_StatusChip[state="error"] {border: 1px solid #e45449;}'
            )
            self._task_progress_caption = QtWidgets.QLabel("0%", self)
            self._task_progress_caption.setObjectName("SMBS_SectionCaption")
            self._task_progress_caption.setWordWrap(True)
            self._task_result_icons = QtWidgets.QWidget(self)
            icons_layout = QtWidgets.QHBoxLayout(self._task_result_icons)
            icons_layout.setContentsMargins(0, 0, 0, 0)
            icons_layout.setSpacing(3)
            self._task_result_buttons = {}
            self._task_results = {}
            self._mesh_task_result_identity = None
            for key in (("FAST", "Mesh") if is_fast_search_enabled() else ("Mesh",)):
                button = QtWidgets.QToolButton(self._task_result_icons)
                button.setObjectName("SMBS_Result" + key)
                button.setAutoRaise(True)
                button.setIcon(QtGui.QIcon(str(_smbs_icon_path(
                    "btn_fast_result_status.svg" if key == "FAST" else "btn_mesh_result_status.svg"
                ))))
                button.clicked.connect(
                    lambda _checked=False, name=key: self._show_task_result(name)
                )
                icons_layout.addWidget(button)
                self._task_result_buttons[key] = button
                self._set_task_result(key, "idle", tr("check_has_not_run_yet")
                                      if key == "Mesh" else tr("search_has_not_run_yet"))
            status_font = self._task_status_chip.font()
            status_font.setBold(True)
            self._task_status_chip.setFont(status_font)

            views = QtWidgets.QTabWidget(self)
            views.setObjectName("SMBS_ViewerTabs")
            from freecad.bendseq.ui.pressbrake_theme import style_tabs
            style_tabs(views)
            self._last_3d_frame_at = -1.0
            self._last_3d_debug_at = -1.0
            self._last_3d_rendered_bend = None
            self._coin_fold_mesh_key = None
            self._coin_fold_mesh_faces = ()
            self._coin_last_error = None
            if self._preview_3d._native:
                self._preview_3d.hide()
            else:
                views.addTab(self._preview_3d, QtGui.QIcon(str(
                    _smbs_icon_path("btn_coin3d_tab.svg")
                )), "Coin3D")
            self._flat_view = Canvas(bend_click_callback=self._select_flat_bend)
            self._flat_view.setObjectName("SMBS_FlatPattern_ManualOrder")
            self._create_flat_scene()
            views.addTab(self._flat_view, QtGui.QIcon(str(
                _smbs_icon_path("btn_flat_sequence_tab.svg")
            )), tr("flat_pattern_sequence"))
            views.currentChanged.connect(self._on_view_changed)

            class CurrentTaskStack(QtWidgets.QStackedWidget):
                """Native scroll height is determined by the visible page."""
                def sizeHint(self):
                    page = self.currentWidget()
                    return page.sizeHint() if page is not None else super().sizeHint()

                def minimumSizeHint(self):
                    page = self.currentWidget()
                    return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

            controls = CurrentTaskStack()
            controls.setObjectName("SMBS_TaskStack")
            controls.setSizePolicy(QtWidgets.QSizePolicy.Preferred,
                                   QtWidgets.QSizePolicy.Preferred)
            controls.currentChanged.connect(lambda *_: controls.updateGeometry())

            from freecad.bendseq.ui.pressbrake_theme import (
                OUTER_MARGIN, SECTION_GAP, section_card, style_action,
            )

            def card(title):
                return section_card(QtCore, QtWidgets, title)

            def scroll_task_page(content, name):
                # Scroll the CONTENT of each task tab (not the tab bar).
                # A minimum-size layout prevents Qt from compressing the
                # controls into the viewport and overlapping them.
                content.setObjectName("SMBS_TaskContent")
                content.layout().setContentsMargins(
                    OUTER_MARGIN, OUTER_MARGIN,
                    OUTER_MARGIN, OUTER_MARGIN,
                )
                content.layout().setSpacing(SECTION_GAP)
                # The page must be able to shrink with the FreeCAD dock.
                content.layout().setSizeConstraint(
                    QtWidgets.QLayout.SetDefaultConstraint
                )
                # FreeCAD's native Tasks dock already provides its own
                # scrolling. A nested QScrollArea creates the unwanted
                # second scrollbar and steals wheel events from controls.
                content.setObjectName(name)
                content.setMinimumSize(0, 0)
                content.setSizePolicy(
                    QtWidgets.QSizePolicy.Preferred,
                    QtWidgets.QSizePolicy.Minimum
                )
                return content

            # Main Task Panel uses the same 20/16px engineering card grid
            # as the preview design. No duplicate playback/controller widgets.
            simulation = QtWidgets.QWidget()
            sim_layout = QtWidgets.QVBoxLayout(simulation)
            # The native Tasks header already says "Simulation": no duplicate
            # section title or large diagnostic card above playback.
            playback = QtWidgets.QWidget(simulation)
            playback.setObjectName("SMBS_FixedPlayback")
            playback_layout = QtWidgets.QVBoxLayout(playback)
            playback_layout.setContentsMargins(0, 0, 0, 0)
            playback_layout.setSpacing(SECTION_GAP)
            sim_layout.addWidget(playback)
            body = QtWidgets.QWidget()
            sim_body = QtWidgets.QVBoxLayout(body)
            sim_body.setContentsMargins(0, 0, 0, 0)
            # Same native TaskView scrolling as SheetMetal and CAM.
            sim_layout.addWidget(body)
            for btn in (
                self.add_part_btn, self.reset_btn, self.prev_step_btn, self.next_step_btn,
                self.fit_btn,
            ):
                style_action(btn, compact=True)
            self.add_part_btn.setObjectName("SMBS_AddPart")
            style_action(self.play_btn, primary=True, compact=True)
            insert(playback_layout, entries[5])  # Reset / Prev / Play-Pause / Next / Fit
            self.slider.setToolTip(
                tr("drag_the_slider_to_preview_the_active_operation_between")
            )
            insert(playback_layout, entries[6])  # angle slider
            self._manual_preview_notice = QtWidgets.QLabel(
                tr("manual_preview_collisions_unchecked")
            )
            self._manual_preview_notice.setWordWrap(True)
            self._manual_preview_notice.hide()
            sim_body.addWidget(self._manual_preview_notice)

            sim_body.setSpacing(SECTION_GAP)
            self._coin_frame_status = QtWidgets.QLabel()
            self._coin_frame_status.setWordWrap(True)
            sim_body.addWidget(self._coin_frame_status)
            self.machine_preview_checkbox = QtWidgets.QCheckBox(tr("show_machine"))
            self.machine_preview_checkbox.setChecked(True)
            self.machine_preview_checkbox.toggled.connect(lambda: self.draw())
            sim_body.addWidget(self.machine_preview_checkbox)
            self._page_simulation = scroll_task_page(
                simulation, "SMBS_SimulationScroll"
            )
            order_card, order_body = card(tr("manual_bend_order_and_checks"))
            self.manual_order_input = QtWidgets.QLineEdit()
            self.manual_order_input.setObjectName("SMBS_ManualOrderInput")
            self.manual_order_input.setAccessibleName(tr("bend_sequence"))
            self.manual_order_input.setPlaceholderText(tr("order_for_example_2_1_3_4"))
            self.manual_order_input.setToolTip(
                tr("enter_the_flat_pattern_bend_labels_such_as_2")
            )
            self.manual_order_input.returnPressed.connect(self._apply_typed_manual_order)
            order_body.addWidget(self.manual_order_input)
            select_lines = QtWidgets.QToolButton()
            select_lines.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
            order_body.addWidget(style_action(select_lines, compact=True))
            # Sequence guidance belongs in tooltips, not a permanent
            # multi-line paragraph above operator controls.
            for btn in (
                self.move_up_btn, self.move_down_btn, self.restore_order_btn,
            ):
                style_action(btn, compact=True)
            insert(order_body, entries[7])  # move up/down/restore grid

            undo_row = QtWidgets.QVBoxLayout()
            undo_row.setSpacing(SECTION_GAP)
            self.manual_undo_btn = style_action(
                QtWidgets.QPushButton(tr("undo_line"))
            )
            self.manual_undo_btn.clicked.connect(self._undo_manual_bend)
            self.manual_clear_btn = style_action(
                QtWidgets.QPushButton(tr("clear"))
            )
            self.manual_clear_btn.clicked.connect(self._clear_manual_order)
            undo_row.addWidget(self.manual_undo_btn)
            undo_row.addWidget(self.manual_clear_btn)
            order_body.addLayout(undo_row)
            self.saved_sequences_btn = style_action(
                QtWidgets.QPushButton(tr("saved_sequences")), compact=True
            )
            self.saved_sequences_btn.setToolTip(
                tr("load_a_manual_sequence_saved_in_this_fcstd_document")
            )
            self.saved_sequences_btn.clicked.connect(
                self._select_saved_sequence
            )
            order_body.addWidget(self.saved_sequences_btn)
            self.auto_orientation_checkbox = QtWidgets.QCheckBox(
                tr("select_workpiece_orientation_0_180")
            )
            self.auto_orientation_checkbox.setChecked(True)
            self.auto_orientation_checkbox.setToolTip(
                tr("occ_can_try_the_opposite_orientation_for_automatically_placed")
            )
            self.auto_orientation_checkbox.setParent(self)
            self.auto_orientation_checkbox.hide()
            self.operations.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
            self.operations.header().setResizeContentsPrecision(24)
            self.operations.header().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
            self.operations.header().setStretchLastSection(True)
            self.operations.setStyleSheet(
                "QTreeWidget#SMBS_Operations {border: 1px solid palette(mid); border-radius: 8px;}"
                "QTreeWidget#SMBS_Operations::item {padding: 4px 2px;}"
                "QHeaderView::section {padding: 4px; border: none;"
                " border-bottom: 1px solid palette(mid);}"
            )
            self.operations.setMaximumHeight(16777215)
            self.operations.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding,
                QtWidgets.QSizePolicy.Expanding,
            )
            insert(order_body, entries[8], 1)  # actual sequence table
            self.manual_simulate_btn = style_action(
                QtWidgets.QPushButton(tr("simulate_without_checking")), compact=True
            )
            self.manual_simulate_btn.setToolTip(
                tr("preview_the_manual_sequence_using_the_latest_valid_3d")
            )
            self.manual_simulate_btn.clicked.connect(
                lambda: self.simulate_manual_order_unverified()
            )
            # Orientation evidence remains in the status and tooltips.
            self.manual_validate_3d_btn = style_action(
                QtWidgets.QPushButton(tr("check_and_show")), primary=True
            )
            self.manual_validate_3d_btn.setObjectName(
                "SMBS_ManualNative3DCheck"
            )
            self.manual_validate_3d_btn.setToolTip(
                tr("check_selected_bends_with_the_fcstd_punch_and_die")
            )
            self.manual_validate_3d_btn.clicked.connect(
                lambda: self._validate_export_manual_order(show_preview=True)
            )
            self.manual_lift_probe_btn = style_action(
                QtWidgets.QPushButton(tr("check_occ_lift_and_show_movement")),
                compact=True,
            )
            self.manual_lift_probe_btn.setObjectName("SMBS_ManualAssistedRetractProbe")
            self.manual_lift_probe_btn.setToolTip(
                tr("available_after_a_confirmed_punch_collision_during_retract_tests")
            )
            self.manual_lift_probe_btn.clicked.connect(self._inspect_assisted_retract)
            self.manual_lift_probe_btn.setEnabled(False)
            self.manual_lift_preview_btn = style_action(
                QtWidgets.QPushButton(tr("preview_assisted_lift_in_simulation")),
                compact=True,
            )
            self.manual_lift_preview_btn.setObjectName("SMBS_ManualAssistedRetractPreview")
            self.manual_lift_preview_btn.setToolTip(
                tr("play_the_full_cycle_and_preview_the_proposed_lift")
            )
            self.manual_lift_preview_btn.clicked.connect(self._play_assisted_retract_preview)
            self.manual_lift_preview_btn.setEnabled(False)
            self.manual_release_probe_btn = style_action(
                QtWidgets.QPushButton(tr("check_lateral_withdrawal_with_occ")),
                compact=True,
            )
            self.manual_release_probe_btn.setObjectName("SMBS_ManualAssistedReleaseProbe")
            self.manual_release_probe_btn.setToolTip(
                tr("explore_lateral_withdrawal_in_both_machine_y_directions_after")
            )
            self.manual_release_probe_btn.clicked.connect(self._inspect_assisted_release)
            self.manual_release_probe_btn.setEnabled(False)
            self.manual_validate_3d_btn.setParent(self)
            self.manual_validate_3d_btn.hide()
            self.manual_lift_probe_btn.setParent(self)
            self.manual_lift_probe_btn.hide()
            self.manual_lift_preview_btn.setParent(self)
            self.manual_lift_preview_btn.hide()
            self.manual_release_probe_btn.setParent(self)
            self.manual_release_probe_btn.hide()
            self.manual_lift_probe_hint = QtWidgets.QLabel(
                tr("assisted_lift_is_experimental_first_identify_a_punch_collision")
            )
            self.manual_lift_probe_hint.setWordWrap(True)
            self.manual_lift_probe_hint.hide()
            # Verification must have a visible result in the Manual
            # workspace, not a file-save dialog as its only feedback.
            self.manual_check_summary = QtWidgets.QLabel(
                tr("select_bends_and_start_the_check")
            )
            self.manual_check_summary.setWordWrap(True)
            self.manual_check_summary.setObjectName("SMBS_ManualCheckSummary")
            order_body.insertWidget(2, self.manual_check_summary)
            order_body.insertWidget(3, self.manual_simulate_btn)
            self.manual_check_details = QtWidgets.QPlainTextEdit()
            self.manual_check_details.setObjectName("SMBS_ManualCheckDetails")
            self.manual_check_details.setReadOnly(True)
            self.manual_check_details.setMaximumHeight(160)
            self.manual_check_details.setPlaceholderText(
                tr("results_for_each_checked_bend_will_appear_here")
            )
            self.manual_check_details.hide()
            order_body.addWidget(self.manual_check_details)
            self.manual_show_collision_btn = style_action(
                QtWidgets.QPushButton(tr("show_collision_in_3d"))
            )
            self.manual_show_collision_btn.setObjectName(
                "SMBS_ShowNativeCollision"
            )
            self.manual_show_collision_btn.setToolTip(
                tr("open_the_3d_viewer_at_the_collision_pose_red")
            )
            self.manual_show_collision_btn.clicked.connect(
                self._show_first_collision_in_3d
            )
            self.manual_show_collision_btn.setEnabled(False)
            self.manual_show_collision_btn.hide()
            self.manual_exact_occ_btn = style_action(
                QtWidgets.QPushButton(tr("open_exact_occ_overlap")),
                compact=True,
            )
            self.manual_exact_occ_btn.setObjectName(
                "SMBS_OpenExactNativeOCCCollision"
            )
            self.manual_exact_occ_btn.setToolTip(
                tr("open_an_unsaved_freecad_document_with_the_actual_tools")
            )
            self.manual_exact_occ_btn.clicked.connect(
                self._open_exact_collision_inspector
            )
            self.manual_exact_occ_btn.setEnabled(False)
            self.manual_exact_occ_btn.hide()
            order_body.addWidget(self.manual_show_collision_btn)
            order_body.addWidget(self.manual_exact_occ_btn)
            sim_body.addWidget(order_card, 1)
            # Keep the live sequence directly beneath the fixed controls.
            playback_layout.addWidget(self.operations, 1)
            if is_fast_search_enabled():
                self.fast_save_template_btn = style_action(
                    QtWidgets.QPushButton(tr("save_verified_bend_template")),
                    compact=True,
                )
                self.fast_save_template_btn.setObjectName(
                    "SMBS_SaveOperatorBendTemplate"
                )
                self.fast_save_template_btn.setToolTip(
                    tr("save_the_known_sequence_and_orientations_as_a_template")
                )
                self.fast_save_template_btn.clicked.connect(
                    self._save_operator_bend_template
                )
                playback_layout.addWidget(self.fast_save_template_btn)
            order_card.hide()
            for widget in (self.manual_order_input, self.manual_simulate_btn,
                           self.saved_sequences_btn, self.manual_check_summary):
                widget.hide()
            select_lines.setAccessibleName(tr("select_bend_lines_edit_order"))
            set_action_icon(select_lines, "btn_select_bend_lines.svg")
            select_lines.setToolTip(tr("select_bend_lines_edit_order"))
            fit_layout = self._playback_button_grid
            index = fit_layout.indexOf(self.fit_btn)
            row, column, _rs, _cs = fit_layout.getItemPosition(index)
            fit_layout.addWidget(select_lines, row, column + 1)
            edit_controls = QtWidgets.QWidget()
            edit_layout = QtWidgets.QHBoxLayout(edit_controls)
            edit_layout.setContentsMargins(0, 0, 0, 0)
            edit_layout.setSpacing(3)
            for button in (self.move_up_btn, self.move_down_btn,
                           self.restore_order_btn, self.manual_undo_btn):
                edit_layout.addWidget(button)
            cancel_edit = QtWidgets.QPushButton(tr("cancel"))
            set_action_icon(cancel_edit, "btn_cancel_editing.svg")
            edit_layout.addWidget(cancel_edit)
            for button, hint in (
                (self.move_up_btn, tr("move_up")),
                (self.move_down_btn, tr("move_down")),
                (self.restore_order_btn, tr("restore_order")),
                (self.manual_undo_btn, tr("undo_last_line")),
                (cancel_edit, tr("cancel_editing")),
            ):
                style_action(button, compact=True)
                button.setText("")
                button.setAccessibleName(hint)
                button.setToolTip(hint)
                button.setMinimumWidth(24)
                button.setMaximumWidth(16777215)
                button.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                     QtWidgets.QSizePolicy.Fixed)
                edit_layout.setStretch(edit_layout.indexOf(button), 1)
            playback_layout.insertWidget(0, edit_controls)
            edit_controls.hide()
            playback_buttons = (self.reset_btn, self.prev_step_btn,
                                self.play_btn, self.next_step_btn)

            def close_sequence_edit_controls():
                # Only lightweight widget state, safe during FAST commit.
                self._manual_selection_enabled = False
                edit_controls.hide()
                select_lines.setAccessibleName(tr("select_bend_lines_edit_order"))
                set_action_icon(select_lines, "btn_select_bend_lines.svg")
                select_lines.setToolTip(tr("select_bend_lines_edit_order"))
                for button in playback_buttons:
                    button.show()

            self._close_sequence_edit_controls = close_sequence_edit_controls

            def finish_sequence(*, cancel):
                if self.session is not None and cancel:
                    self._apply_manual_order(self._sequence_before_edit)
                    self._manual_sequence_prefix = list(self._prefix_before_edit)
                    self._sync_manual_order_input()
                close_sequence_edit_controls()
                if self.session is not None:
                    self._configure_for_active_bend()
                    self._draw_flat_pattern(reset_camera=False)

            def toggle_sequence():
                if self.session is None:
                    self.activate_manual_mode()
                elif not edit_controls.isHidden():
                    finish_sequence(cancel=False)
                else:
                    self._sequence_before_edit = list(self.session.bend_order)
                    self._prefix_before_edit = list(self._manual_sequence_prefix)
                    self.activate_manual_mode()
                    edit_controls.show()
                    select_lines.setAccessibleName(tr("apply_bend_sequence"))
                    set_action_icon(select_lines, "btn_apply.svg")
                    select_lines.setToolTip(tr("apply_bend_sequence"))
                    for button in playback_buttons:
                        button.hide()
                    self._update_operations_visual_state()

            select_lines.clicked.connect(toggle_sequence)
            cancel_edit.clicked.connect(lambda: finish_sequence(cancel=True))
            # One shared collision navigator follows the Mesh result across pages.
            self.mesh_show_collision_btn = style_action(
                QtWidgets.QPushButton(tr("show_collision_in_3d"), self), compact=True,
            )
            self.mesh_show_collision_btn.setToolTip(
                tr("show_the_next_confirmed_collision_return_to_the_standard")
            )
            self.mesh_show_collision_btn.clicked.connect(self._show_next_mesh_collision)
            self.mesh_show_collision_btn.hide()
            self.mesh_show_collision_btn.setAccessibleName(tr("mesh_next_view"))

            # RETRACT warning belongs to Settings, not Simulation.
            self.retract_warning_checkbox = QtWidgets.QCheckBox(
                tr("retract_continue_2d_search_with_a_warning")
            )
            self.retract_warning_checkbox.setChecked(False)
            self.retract_warning_checkbox.setToolTip(
                tr("diagnostic_only_approach_bending_bottom_and_backgauge_intersections_block")
            )

            tooling = QtWidgets.QWidget()
            td_layout = QtWidgets.QVBoxLayout(tooling)
            tooling_card, tooling_body = card("")
            # One tooling context from the native toolbar, with exactly
            # two internal pages requested by the operator.
            tool_main = QtWidgets.QWidget()
            tool_main_layout = QtWidgets.QFormLayout(tool_main)
            tool_main_layout.setContentsMargins(0, 0, 0, 0)
            tool_main_layout.setSpacing(SECTION_GAP)
            tool_main_layout.setFieldGrowthPolicy(
                QtWidgets.QFormLayout.AllNonFixedFieldsGrow
            )
            # Wrap long translated field names when the dock is narrow.
            tool_main_layout.setRowWrapPolicy(
                QtWidgets.QFormLayout.WrapLongRows
            )
            tool_main_layout.setLabelAlignment(
                QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter
            )
            for combo in (self.select_punch_combo, self.select_die_combo):
                combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
                combo.setMinimumContentsLength(8)
            self.select_punch_combo.setMinimumWidth(0)
            self.select_die_combo.setMinimumWidth(0)
            self.select_punch_combo.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
            )
            self.select_die_combo.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
            )
            tool_main_layout.addRow(tr("punch"), self.select_punch_combo)
            tool_main_layout.addRow(tr("die"), self.select_die_combo)
            # Keep diagnostics in the shared task status area, not
            # as an extra paragraph below the two selectors.
            self.tooling_status.setParent(self)
            self.tooling_status.hide()
            tooling_body.addWidget(tool_main)
            self.tool_library_btn = style_action(
                QtWidgets.QPushButton(tr("tooling_library"))
            )
            self.tool_library_btn.clicked.connect(self.open_full_tooling_library)
            tooling_body.addWidget(self.tool_library_btn)
            td_layout.addWidget(tooling_card)
            td_layout.setAlignment(QtCore.Qt.AlignTop)
            self._page_tooling = scroll_task_page(
                tooling, "SMBS_ToolingScroll"
            )
            # All active tooling widgets have been reparented.
            self.tooling_group.deleteLater()

            settings = QtWidgets.QWidget()
            settings_layout = QtWidgets.QVBoxLayout(settings)
            advanced = QtWidgets.QWidget(settings)
            advanced_layout = QtWidgets.QVBoxLayout(advanced)
            advanced_layout.setContentsMargins(0, 0, 0, 0)
            advanced_layout.setSpacing(SECTION_GAP)

            cycle_card, cycle_body = card(tr("simulation_mode"))
            style_action(self.cycle_config_btn)
            insert(cycle_body, entries[3])  # Mode / Full Cycle / Speed
            # Only used by automatic search: deliberately hidden in ManualMode.
            self.retract_warning_checkbox.hide()
            settings_layout.addWidget(cycle_card)

            from freecad.bendseq.core.kinematics2d.operation_cost import OperationWeights
            preferences = NativePreferences(QtCore)
            self._operation_weights = {
                key: float(preferences.value("operation_weights/" + key, default, type=float))
                for key, default in OperationWeights().to_dict().items()
            }

            diagnostics_card, diagnostics_body = card(
                tr("results_diagnostics")
            )
            diagnostics_body.addWidget(self.physical_check_result)
            insert(diagnostics_body, entries[9])
            advanced_layout.addWidget(diagnostics_card)

            if is_debug_log_enabled():
                self.trace_checkbox = QtWidgets.QCheckBox(self)
                self.trace_checkbox.hide()
                self.trace_status = QtWidgets.QLabel(self)
                self.trace_status.hide()

            advanced_toggle = style_action(
                QtWidgets.QPushButton(tr("advanced")), compact=True
            )
            advanced_toggle.setCheckable(True)
            set_action_icon(advanced_toggle, "btn_advanced.svg")
            advanced_toggle.setChecked(False)
            advanced_toggle.setToolTip(
                tr("tooling_parameters_additional_occ_checks_and_diagnostics")
            )
            advanced_toggle.toggled.connect(advanced.setVisible)
            settings_layout.addWidget(advanced_toggle)
            settings_layout.addWidget(advanced)
            advanced.hide()
            settings_layout.addStretch(1)
            self._page_settings = scroll_task_page(
                settings, "SMBS_SettingsScroll"
            )

            # Core pages match the operator toolbar actions.
            # Only the selected page is shown. Specialist QDialogs may be
            # temporarily added and removed without creating tabs.
            page_specs = (
                (tr("tooling_ab652d22"), self._page_tooling),
                (tr("simulation"), self._page_simulation),
                (tr("settings"), self._page_settings),
            )
            self._task_page_titles = {}
            for name, page in page_specs:
                controls.addWidget(page)
                self._task_page_titles[page] = name
            root.addWidget(views, 1)
            self._viewer_tabs = views
            self._task_stack = controls
            self._native_task_panel = None
            self.show_task_panel_btn = QtWidgets.QPushButton(tr("show_controls"))
            self.show_task_panel_btn.setObjectName("SMBS_ShowTaskPanel")
            self.show_task_panel_btn.clicked.connect(
                lambda: show_workspace_controls(self)
            )
            root.addWidget(self.show_task_panel_btn)
            self.show_task_panel_btn.hide()
            self._apply_svg_button_icons()
            self._task_stack.installEventFilter(self)
            self._apply_context_width(360)

        def _apply_context_width(self, width):
            """Keep operator information useful at narrow Tasks widths."""
            compact = int(width) < 590
            # Keep orientation and verdicts visible in the narrow Tasks pane.
            for col in (3, 4, 5, 6):
                self.operations.setColumnHidden(col, compact)

        def open_tooling_settings_dialog(self):
            """Show the single tooling page, without nested tabs."""
            show_workspace_controls(self, tab=0)

        def open_settings_dialog(self):
            """Show all configuration controls on one contextual page."""
            show_workspace_controls(self, tab=2)

        def _apply_svg_button_icons(self):
            """Use the same industrial SVG family in task controls.

                Only the visual presentation is modified. The existing
                QPushButton instances, signals and enabled states are retained.
                QtSvg renders the assets in FreeCAD's bundled Qt runtime.
                """
            icon_pairs = (
                (self.play_btn, "btn_play.svg"),
                (self.prev_step_btn, "btn_previous_step.svg"),
                (self.next_step_btn, "btn_next_step.svg"),
                (self.reset_btn, "btn_simulation_reset.svg"),
                (self.fit_btn, "btn_fit_view.svg"),
                (self.move_up_btn, "btn_move_up.svg"),
                (self.move_down_btn, "btn_move_down.svg"),
                (self.saved_sequences_btn, "btn_saved_sequences.svg"),
                (self.manual_simulate_btn, "btn_simulate_without_checking.svg"),
                (self.manual_validate_3d_btn, "btn_check_and_show.svg"),
                (self.manual_lift_probe_btn, "btn_occ_lift.svg"),
                (self.manual_lift_preview_btn, "btn_lift_preview.svg"),
                (self.manual_release_probe_btn, "btn_occ_withdraw.svg"),
                (self.manual_show_collision_btn, "btn_show_collision_3d.svg"),
                (self.manual_exact_occ_btn, "btn_occ_overlap.svg"),
                (self.mesh_show_collision_btn, "btn_mesh_collisions.svg"),
                (self.restore_order_btn, "btn_restore_order.svg"),
                (self.manual_undo_btn, "btn_undo_last_line.svg"),
                (self.manual_clear_btn, "btn_clear_order.svg"),
                (self.show_task_panel_btn, "btn_show_controls.svg"),
                (self.tool_library_btn, "btn_simulation_tool_library.svg"),
                (self.cycle_config_btn, "btn_cycle_settings.svg"),
            )
            if is_fast_search_enabled():
                icon_pairs += ((self.fast_save_template_btn, "btn_save_bend_template.svg"),)
            for widget, icon_name in icon_pairs:
                set_action_icon(widget, icon_name)
            for widget in (self.reset_btn, self.prev_step_btn, self.play_btn,
                           self.next_step_btn, self.fit_btn):
                widget.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
                if not widget.accessibleName():
                    widget.setAccessibleName(widget.toolTip() or widget.text())

    return WorkspaceLayout
