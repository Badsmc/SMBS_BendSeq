"""Initialize workspace state and construct controls before layout."""
from __future__ import annotations

from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event, is_debug_log_enabled
from ..ui.workbench_preferences import simulation_defaults
from ..ui.mesh_preferences import mesh_grouped_view, mesh_transparency
from ..core.kinematics2d.tooling_25d import ToolLibrary25D, ToolingSetup2D
from ..feature_flags import is_debug_enabled
from freecad.bendseq.ui.item_views import click_only_rows
from ..ui.localization import tr
from ..ui.native_preferences import NativePreferences
from ..ui.workspace_widgets import _button, _playback_button
from .workspace_runtime import _error, _log, _pressbrake_user_data_directory, _qt_validity_check


def _tooling_status_text(setup):
    """Present headless tooling status in the FreeCAD interface language."""
    status = setup.geometry_status_summary()
    geometry = {
        "NONE": tr("none_selected"),
        "INVALID": tr("invalid"),
        "NEEDS_ALIGNMENT": tr("needs_alignment"),
        "IMPORTED": tr("imported"),
        "VERIFIED": tr("verified"),
    }.get(status, status)
    result = tr(
        "punch_die_geometry_collision_not_checked",
        punch=setup.punch.name if setup.punch is not None else "—",
        die=setup.die.name if setup.die is not None else "—",
        geometry=geometry,
    )
    if setup.match_active_bend_length:
        length = (tr("mm_94cbf584", length=setup.active_bend_length_mm)
                  if setup.active_bend_length_mm else tr("active_bend"))
        result += tr("tool_length_virtual", length=length)
    return result


def initialize_workspace(self, library_root, QtCore, get_runtime_git_info):
    self.session = None
    self._machine_mode = None
    self._folding_mode = None
    self._activating_part = False
    self._activated_unfold = None
    self._simulation_source = None
    self.tool_library = ToolLibrary25D(library_root=library_root)
    self._operation_overrides = {}
    self.tooling_setup = ToolingSetup2D(match_active_bend_length=True)
    self.execution_mode, self.cycle_config = simulation_defaults()
    self.press_cycle = None
    self._machine_pose_fault = None
    self.motion_trace = None
    self._trace_frame_dt = None
    self._trace_directory = (
        _pressbrake_user_data_directory() / "pressbrake_traces" if is_debug_enabled() else None
    )
    self.runtime_git_info = get_runtime_git_info() if is_debug_log_enabled() else {}
    self._saved_full_sequences = []
    self._preview_only_planar_order = None
    self._partial_preview_limit = None
    self._manual_sequence_prefix: list[str] = []
    self._automatic_loading = {}
    self._manual_orientation_order = ()
    self._manual_orientation_by_bend = {}
    self._manual_orientation_overrides: dict[str, bool] = {}
    # The staging timeline has separate 0°/180° choices for B03.1,
    # B03.2, etc. Never key these by the shared physical bend ID.
    self._manual_operation_orientation_overrides: dict[str, bool] = {}
    # Orientations proposed by FAST are shown in simulation,
    # but must NOT become immutable user pins on the next search.
    self._fast_advisory_orientation_keys: set[str] = set()
    self._last_manual_sequence_report = None
    self._latest_mesh_collision = None
    self._collision_preview_tools = {}
    self._mesh_collision_hits = ()
    self._mesh_collision_index = None
    self._mesh_collision_identity = None
    self._mesh_collision_content_identity = None
    self._mesh_grouped = mesh_grouped_view(QtCore)
    self._mesh_sheet_transparency, self._mesh_tool_transparency = mesh_transparency()
    self._collision_inspection = None
    self._alternate_retract_inspection = None
    self._last_assisted_lift_inspection = None
    self._last_assisted_lift_report = None
    self._collision_display_active = False
    self._manual_3d_verdicts = {}
    self._manual_retract_verdicts = {}
    self._backgauge_settings = NativePreferences(QtCore)
    self.backgauge_model = None
    # FCStd-specific clamp settings override the shared tooling
    # library only for this loaded document; never mutate it on open.
    self._project_clamp_config = None
    self._backgauge_preview_cache = {}
    self._tooling_sections_preview = None
    self._machine_gauge_envelope_cache = None
    # Preserve the exact S/Z candidate accepted by the search.
    # Otherwise a GUI redraw would recompute the primary gauge
    # and depict a different setup from the chosen DFS branch.
    self._selected_planar_gauge_order = ()
    self._selected_planar_gauge_positions = {}
    self._selected_planar_gauge_model_id = None
    self._ergonomic_loading_cache_key = None
    self._ergonomic_loading_cache = {}
    self._ergonomic_loading_cache_status = "NO_PART"
    self._ergonomic_loading_status = "NO_REAR_GAUGE"
    if self._backgauge_settings.value(
        "backgauge/enabled", False, type=bool
    ):
        from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
        import json
        raw_config = self._backgauge_settings.value(
            "backgauge/config_json", "", type=str)
        if raw_config:
            try:
                self.backgauge_model = BackgaugeModel2D.from_dict(
                    json.loads(raw_config)
                )
            except (ValueError, TypeError, KeyError) as exc:
                _error("Backgauge configuration rejected: " + str(exc))
    self._default_backgauge = self.backgauge_model
    self._manual_selection_enabled = False
    self._manual_preview_unverified = False
    self._smbs_document_name = None
    self._smbs_fcstd_observer = None
    self._smbs_allow_auto_embed = False
    self._embedded_diagnostics_history = None
    self._conditional_bends_status: dict[str, str] = {}
    self._staged_dnd_pending = False
    self._staged_dnd_in_progress = False
    if is_debug_log_enabled():
        _log(
            "PressBrakeSim startup: module={} | branch={} | commit={}".format(
                self.runtime_git_info["module_file"],
                self.runtime_git_info["git_branch"],
                self.runtime_git_info["git_commit"],
            )
        )
        _desktop_debug_event(
            "SMBS_RUNTIME_READY",
            runtime=self.runtime_git_info,
            qt_version=QtCore.qVersion(),
            qt_binding=QtCore.__name__,
            cycle_config={
                "initial_clearance_mm":
                    self.cycle_config.initial_clearance_mm,
                "mode": self.execution_mode.value,
            },
        )
    self.angle = 0.0
    self.playing = False
    self._last_tick_monotonic: float | None = None
    self._closing = False
    self._qt_is_valid = _qt_validity_check(QtCore)
    self._recovery_ready = False
    from ..bcode.workspace import sync_views
    self._program_sync = QtCore.QTimer(self)
    self._program_sync.timeout.connect(lambda: self._refresh_mesh_evidence_if_stale())
    self._program_sync.timeout.connect(lambda: sync_views(self))
    self._program_sync.start(400)
    self._recovery_timer = QtCore.QTimer(self)
    self._recovery_timer.timeout.connect(self._autosave_plan)
    self.timer = QtCore.QTimer(self)
    self.timer.setTimerType(QtCore.Qt.PreciseTimer)
    self.timer.setInterval(25)  # 40 Hz Qt playback
    self.timer.timeout.connect(self.advance)

def build_controls(self, QtCore, QtWidgets, widget_types, slider_scale, orientation_column):
    self.setMinimumWidth(0)
    self.setObjectName("SMBS_ViewerRoot")
    # The host FreeCAD style paints the viewport and viewer tabs.
    # No colored borders, background fills or pseudo-native QSS.

    from freecad.bendseq.ui.pressbrake_theme import (
        OUTER_MARGIN, SECTION_GAP,
    )
    root = QtWidgets.QVBoxLayout(self)
    root.setContentsMargins(
        OUTER_MARGIN, OUTER_MARGIN,
        OUTER_MARGIN, OUTER_MARGIN,
    )
    root.setSpacing(SECTION_GAP)
    title = QtWidgets.QLabel("PressBrakeSim")
    # Keep its layout slot. The MDI title already names
    # the simulator. A second large heading wastes CAD space.
    title.hide()
    root.addWidget(title)

    self.status = widget_types.status_label(
        self, tr("select_a_sheet_metal_part_in_freecad_and_click")
    )
    self.status.setWordWrap(True)
    root.addWidget(self.status)


    # Phase 5A: Tooling section (Import / Select / Align / Reset / Hide-Show / Library)
    self.tooling_group = QtWidgets.QGroupBox(tr("tooling_punch_and_die"))
    t_layout = QtWidgets.QVBoxLayout(self.tooling_group)
    t_layout.setContentsMargins(16, 16, 16, 16)
    t_layout.setSpacing(16)

    t_row2 = QtWidgets.QHBoxLayout()
    t_row2.addWidget(QtWidgets.QLabel(tr("punch_ba8192e8")))
    self.select_punch_combo = QtWidgets.QComboBox()
    self.select_punch_combo.currentIndexChanged.connect(self._on_punch_combo_changed)
    t_row2.addWidget(self.select_punch_combo, 1)
    t_layout.addLayout(t_row2)

    t_row3 = QtWidgets.QHBoxLayout()
    t_row3.addWidget(QtWidgets.QLabel(tr("die_f845e0f8")))
    self.select_die_combo = QtWidgets.QComboBox()
    self.select_die_combo.currentIndexChanged.connect(self._on_die_combo_changed)
    t_row3.addWidget(self.select_die_combo, 1)
    t_layout.addLayout(t_row3)

    self.tooling_status = QtWidgets.QLabel(_tooling_status_text(self.tooling_setup))
    self.tooling_status.setWordWrap(True)
    t_layout.addWidget(self.tooling_status)
    self.physical_check_result = widget_types.result_label(
        self, tr("unverified_collision_check_has_not_been_run")
    )
    self.physical_check_result.setWordWrap(True)
    t_layout.addWidget(self.physical_check_result)
    root.addWidget(self.tooling_group)

    # Retain the orientation feedback sink used by diagnostics.
    self.loading_orientation_status = QtWidgets.QLabel(self)
    self.loading_orientation_status.hide()

    self._auto_select_default_tooling()
    self._refresh_tooling_combos()

    from freecad.bendseq.ui.coin3d_viewer import create_coin_viewer
    self._preview_3d = create_coin_viewer(self)
    _desktop_debug_event(
        "COIN3D_RENDERER_SELECTED",
        available=self._preview_3d._available,
        native_document_view=self._preview_3d._native,
    )
    root.addWidget(self._preview_3d, 1)

    row = QtWidgets.QGridLayout()
    row.setHorizontalSpacing(3)
    row.setVerticalSpacing(3)
    # One playback button owns Play, Pause and Resume, with step
    # navigation immediately on either side.
    self.reset_btn = _playback_button(QtCore, QtWidgets, tr("reset"), self.reset, False)
    self.prev_step_btn = _playback_button(QtCore, QtWidgets, "|<<", self.previous_step, False)
    self.play_btn = _playback_button(
        QtCore, QtWidgets, tr("play"), self._toggle_play_pause, False
    )
    self.play_btn.setToolTip(tr("play_pause_or_resume_the_selected_simulation_mode"))
    self.next_step_btn = _playback_button(QtCore, QtWidgets, ">>|", self.next_step, False)
    self.fit_btn = _playback_button(QtCore, QtWidgets, tr("fit"), self.fit, True)
    buttons = (
        self.reset_btn, self.prev_step_btn, self.play_btn,
        self.next_step_btn, self.fit_btn,
    )
    captions = (tr("reset"),
                "← " + tr("step_ee899dd5"), self.play_btn.toolTip(),
                tr("step_ee899dd5") + " →", tr("fit"))
    row.setColumnMinimumWidth(0, 0)
    for col, (widget, caption) in enumerate(zip(buttons, captions)):
        # Native compact controls: one row, no separate labels and
        # no duplicate Pause button. Text updates in the original
        # _sync_playback_buttons() callback.
        widget.setToolTip(caption)
        # The native Qt style supplies the size hint.
        row.addWidget(widget, 0, col)
        row.setColumnStretch(col, 0)
    root.addLayout(row)
    self._playback_button_grid = row

    self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
    self.slider.setRange(0, 90 * slider_scale)
    self.slider.setEnabled(False)
    self.slider.valueChanged.connect(self._on_slider_changed)
    root.addWidget(self.slider)


    order_row = QtWidgets.QGridLayout()
    order_row.setHorizontalSpacing(6)
    order_row.setVerticalSpacing(6)
    self.move_up_btn = _button(QtWidgets, tr("move_up_b7f3da21"), self.move_selected_up, False)
    self.move_down_btn = _button(QtWidgets, tr("move_down_89fe1ada"), self.move_selected_down, False)
    self.restore_order_btn = _button(QtWidgets, tr("restore_order_22643a41"), self.restore_order, False)
    order_row.addWidget(self.move_up_btn, 0, 0)
    order_row.addWidget(self.move_down_btn, 0, 1)
    order_row.addWidget(self.restore_order_btn, 1, 0, 1, 2)
    order_row.setColumnStretch(0, 0)
    order_row.setColumnStretch(1, 0)
    order_row.setColumnStretch(2, 1)
    root.addLayout(order_row)

    self.operations = click_only_rows(widget_types.operations_tree(), QtCore)
    self.operations.stage_drop_owner = self
    self.operations.setHeaderLabels([
        tr("step_ee899dd5"), tr("bend"), "180°", tr("target"), tr("current_angle"), tr("before_bend_mm"),
        tr("gauge_s_mm"), tr("status"), tr("retract"), tr("prebend"), tr("punch") + " / " + tr("die"),
        "L", tr("punch"), tr("die"),
    ])
    self.operations.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
    self.operations.setDefaultDropAction(QtCore.Qt.MoveAction)
    self.operations.setDropIndicatorShown(True)
    self.operations.setDragEnabled(False)
    # Process a successful drop exactly once, *after* Qt exits
    # its native dropEvent. rowsMoved can arrive mid-drop when
    # embedded row widgets are still owned by Qt.
    self.operations.headerItem().setToolTip(
        orientation_column,
        tr("rotate_the_blank_180_around_the_vertical_axis_for"),
    )
    self.operations.setRootIsDecorated(False)
    self.operations.setObjectName("SMBS_Operations")
    self.operations.setToolTip(
        tr("before_bend_gives_the_flat_pattern_distance_to_the")
        + tr("drag_the_rows_after_adding_a_pre_bend_the")
    )
    self.operations.setAlternatingRowColors(True)
    self.operations.setMinimumHeight(max(168, self.operations.fontMetrics().height() * 10))
    self.operations.itemClicked.connect(self._on_operation_selected)
    self.operations.itemChanged.connect(self._on_operation_orientation_changed)
    self.operations.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
    from ..ui.operation_editor import install
    install(self, QtCore, QtWidgets)
    root.addWidget(self.operations)

    self.check_result = QtWidgets.QLabel(self)
    self.check_result.setWordWrap(True)
    self.check_result.hide()

    self._install_workspace_layout(root, QtCore, QtWidgets)
    self._default_operation_weights = self._operation_weights.copy()
    self._flange_warning_banner = QtWidgets.QLabel(self)
    self._flange_warning_banner.setObjectName("SMBS_FlangeDieWarning")
    self._flange_warning_banner.setWordWrap(True)
    self._flange_warning_banner.setTextFormat(QtCore.Qt.PlainText)
    warning_font = self._flange_warning_banner.font()
    warning_font.setBold(True)
    self._flange_warning_banner.setFont(warning_font)
    self._flange_warning_banner.hide()
    root.insertWidget(1, self._flange_warning_banner)
    self._flange_warning_signature = None
    self._flange_warning_notified = None
    if is_debug_log_enabled():
        self._install_automatic_debug_ui_signals(QtWidgets)
    self._last_debug_frame_at = 0.0
    self._last_debug_frame_signature = None
    self.draw()
