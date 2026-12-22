"""Per-operation tooling editor in the existing FreeCAD task stack."""
from dataclasses import replace
from math import dist, isfinite

from ..core.kinematics2d.punch_orientation import oriented_punch
from ..core.kinematics2d.tooling_25d import ToolKind, ValidationStatus
from ..core.kinematics2d.virtual_segments import layout, stationed_punch
from freecad.bendseq.ui.item_views import click_only_rows
from .localization import tr, tr_message
from .tool_section_preview import draw_tool_section


def operation_setup(base, punch, die, bend_length, manual_length=None, clamps=None, *, die_length=None):
    """Build a private virtual setup. Never mutate the library or the global assembly."""
    length = bend_length if manual_length is None else manual_length
    if die_length is not None and (not isfinite(die_length) or die_length <= 0):
        raise ValueError(tr("invalid_configuration"))
    if not isfinite(length) or length <= 0:
        raise ValueError(tr("invalid_configuration"))
    if punch is None or die is None:
        raise ValueError(tr("select_a_punch_and_die_first"))
    station, upper, valid = stationed_punch(punch, length, clamps)
    minimum = 0
    if (not upper and getattr(clamps, "min_clamps_under_punch", 1) > 1
            and clamps.centres_mm and length <= clamps.width_mm):
        # A geometry-only proposal must still pass stock, seam and overhang checks.
        x, trial, ok = stationed_punch(punch, length, replace(clamps, min_clamps_under_punch=1))
        total = sum(row[0] for row in trial)
        if ok and trial and length-1e-6 <= total <= clamps.width_mm and x in clamps.centres_mm:
            minimum = clamps.min_clamps_under_punch
            station, upper = x, trial
            if manual_length is None and total > length + 1e-6:
                die_length = die_length or length
                length = manual_length = total
    parts = (upper, layout(die, die_length or length, punch=False))
    if clamps is not None and not parts[0]:
        from ..core.kinematics2d.virtual_segments import inventory
        if not valid or inventory(punch)[0] in ("LOADED", "INVALID"):
            raise ValueError(tr("no_punch_supported_by_the_specified_clamps"))
    return replace(base, punch=punch, die=die, visible=True, aligned=False,
                   aligned_bend_id=None, tool_assembly=None, station_layout=None, punch_section_offsets_xm=(),
                   die_section_offsets_xm=(), match_active_bend_length=True,
                   active_bend_length_mm=length, length_override_mm=manual_length,
                   station_unsupported=bool(minimum), preview_clamp_minimum=minimum,
                   station_xm_mm=station, virtual_segments=parts, die_length_override_mm=die_length)


def horn_option(panel, punch, length):
    from ..core.kinematics2d.horn_punch import paired_candidate
    from .mesh_preferences import shortfall_limits
    try:
        candidate = paired_candidate(punch, length, shortfall_limits()[0], panel._virtual_clamps())
        if candidate and round(candidate[0], 2) == candidate[0]:
            return candidate
    except (ValueError, RuntimeError, TypeError, OSError, ImportError):
        return None


def horn_label(parts):
    sizes = " + ".join(f"{n:g}" for n, _, _ in parts)
    return f"{tr('horn_cut')} · {tr('left')} + {tr('right')} · {sizes} {tr('unit_mm')}"


def show_editor(panel, step, core, gui, qt, embed):
    session = panel.session
    op = step.operation_id
    length = dist(*session.fold_state.bends[step.bend_id].axis_xyz)
    current = panel._operation_tools().get(op, panel.tooling_setup)
    title = f"{tr('bend')} {op} · {tr('punch')} / {tr('die')}"
    dialog = qt.QDialog(panel)
    box = qt.QVBoxLayout(dialog)
    pickers = []
    for kind, key, color in ((ToolKind.PUNCH, "punch", "#bf7253"), (ToolKind.DIE, "die", "#428b90")):
        selected = getattr(current, key) or getattr(panel.tooling_setup, key)
        tools = [t for t in panel.tool_library.list_tools(kind)
                 if t.validation_status != ValidationStatus.INVALID]
        if selected is not None and selected.validation_status != ValidationStatus.INVALID:
            tools = [selected] + [t for t in tools if t.tool_id != selected.tool_id]
        box.addWidget(qt.QLabel(tr(key)))
        view = click_only_rows(qt.QListWidget(), core)
        view.setObjectName("SMBS_Operation_" + key)
        view.setViewMode(qt.QListView.IconMode)
        view.setMovement(qt.QListView.Static)
        view.setResizeMode(qt.QListView.Adjust)
        view.setStyleSheet("QListWidget::item {border: 2px solid transparent; border-radius: 6px;}"
                           "QListWidget::item:selected {border-color: palette(highlight); background: palette(alternate-base); color: palette(text);}")
        view.setVerticalScrollMode(qt.QAbstractItemView.ScrollPerPixel)
        view.setIconSize(core.QSize(86, 66))
        view.setGridSize(core.QSize(95, 96))
        view.setMinimumHeight(108)
        view.setSelectionMode(qt.QAbstractItemView.SingleSelection)
        for tool in tools:
            item = qt.QListWidgetItem(str(tool.tool_id))
            item.setToolTip(f"{tool.name} · {tool.tool_id}")
            try:
                outer, holes = tool.local_polygons()
                image = draw_tool_section((outer, *holes), gui.QColor(color), core, gui, opacity=210)
                item.setIcon(gui.QIcon(image))
            except (TypeError, ValueError, RuntimeError, AttributeError, OSError):
                item.setText(tool.name)
            view.addItem(item)
        if tools and selected is tools[0]:
            view.setCurrentRow(0)
        box.addWidget(view)
        pickers.append((view, tools))
    reverse = qt.QCheckBox(f"{tr('punch')} · 180°")
    reverse.setObjectName("SMBS_OperationPunchReverse")
    punch_view, punches = pickers[0]

    original_icons = [punch_view.item(i).icon() for i in range(len(punches))]

    def preview_mount(checked):
        row = punch_view.currentRow()
        if row < 0:
            return
        profile = oriented_punch(punches[row], checked)
        try:
            outer, holes = profile.local_polygons()
            image = draw_tool_section((outer, *holes), gui.QColor("#bf7253"), core, gui, opacity=210)
            punch_view.item(row).setIcon(gui.QIcon(image))
        except (TypeError, ValueError, RuntimeError, AttributeError, OSError):
            punch_view.item(row).setIcon(original_icons[row])

    def show_mount(row):
        for i, icon in enumerate(original_icons):
            if i != row:
                punch_view.item(i).setIcon(icon)
        reverse.setChecked(row >= 0 and bool(getattr(punches[row], "punch_reversed", False)))

    reverse.toggled.connect(preview_mount)
    punch_view.currentRowChanged.connect(show_mount)
    show_mount(punch_view.currentRow())
    box.addWidget(reverse)
    follow = qt.QCheckBox(tr("virtual_tool_length_equals_bend_length"))
    spin = qt.QDoubleSpinBox()
    spin.setObjectName("SMBS_OperationLength")
    spin.setDecimals(2)
    spin.setRange(.01, max(100000., length))
    spin.setSuffix(" " + tr("unit_mm"))
    override = current.length_override_mm
    spin.setValue(override or length)
    follow.setChecked(override is None)
    spin.setEnabled(not follow.isChecked())
    follow.toggled.connect(spin.setDisabled)
    follow.toggled.connect(lambda checked: spin.setValue(length) if checked else None)
    box.addWidget(follow)
    die_spin = qt.QDoubleSpinBox()
    die_spin.setObjectName("SMBS_OperationDieLength")
    die_spin.setDecimals(2)
    die_spin.setRange(0, max(100000., length))
    die_spin.setSuffix(" " + tr("unit_mm"))
    die_spin.setSpecialValueText("= " + tr("punch"))
    die_spin.setValue(current.die_length_override_mm or 0)

    line = qt.QLineEdit()
    line.setObjectName("SMBS_BendLineLength")
    line.setReadOnly(True)
    line.setText(spin.locale().toString(length, "f", spin.decimals()) + spin.suffix())
    lengths = qt.QGridLayout()
    for column, (key, field) in enumerate((("punch", spin), ("die", die_spin), ("pdf_content_bend_axis", line))):
        label = qt.QLabel(tr(key))
        label.setWordWrap(True)
        label.setBuddy(field)
        lengths.addWidget(label, 0, column)
        lengths.addWidget(field, 1, column)
        lengths.setColumnStretch(column, 1)
    box.addLayout(lengths)
    horns = qt.QPushButton()
    horns.setObjectName("SMBS_OperationHornPair")
    horns.setToolTip(tr("horn_hint"))
    box.addWidget(horns)
    station_button = qt.QPushButton(tr("tool_layout")+" · "+op)
    station_button.setObjectName("SMBS_EditOperationStation")
    box.insertWidget(0, station_button)
    spin.setKeyboardTracking(False)
    die_spin.setKeyboardTracking(False)
    feedback = qt.QLabel()
    feedback.setWordWrap(True)
    box.addWidget(feedback)
    buttons = qt.QHBoxLayout()
    apply = qt.QPushButton(tr("apply"))
    reset = qt.QPushButton(tr("reset"))
    cancel = qt.QPushButton(tr("cancel"))
    reset.setEnabled(op in panel._operation_overrides)
    for button in (apply, reset, cancel):
        buttons.addWidget(button)
    box.addLayout(buttons)

    from ..commands.auto_tooling import segment_summary
    suggestion = requested = None

    def selection():
        return (punch_view.currentRow(), pickers[1][0].currentRow(), reverse.isChecked(),
                follow.isChecked(), spin.value(), die_spin.value(), requested)

    original = selection()

    def build():
        if getattr(current, "station_layout", None) and selection() == original:
            return current
        punch, die = (tools[view.currentRow()] for view, tools in pickers)
        setup = operation_setup(panel.tooling_setup, oriented_punch(punch, reverse.isChecked()), die, length,
                                None if follow.isChecked() else spin.value(), panel._virtual_clamps(),
                                die_length=die_spin.value() or None)
        if requested and (setup.active_bend_length_mm, setup.station_xm_mm, setup.virtual_segments[0]) != requested:
            raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))
        return setup

    def update(*_):
        ready = all(view.currentRow() >= 0 for view, _ in pickers)
        apply.setEnabled(False)
        if not ready:
            feedback.setText(tr("select_a_punch_and_die_first"))
            return
        try:
            setup = build()
        except (ValueError, RuntimeError, TypeError, OSError) as exc:
            feedback.setText(tr_message(exc))
            return
        apply.setEnabled(True)
        summary = segment_summary(setup)
        if setup.station_xm_mm:
            summary += f" · X = {setup.station_xm_mm:+g} " + tr("unit_mm")
        notes = [summary]
        if min(setup.active_bend_length_mm, setup.die_length_override_mm or length) < length-1e-6:
            notes.append(tr("shortfall_warning"))
        notes.append(tr("run_mesh_again_for_the_current_part_and_tooling"))
        feedback.setText("\n".join(filter(None, notes)))

    def refresh_horns(*_):
        nonlocal suggestion, requested
        suggestion = requested = None
        row = punch_view.currentRow()
        if row >= 0:
            suggestion = horn_option(panel, punches[row], length)
        horns.setVisible(bool(suggestion))
        if suggestion:
            horns.setText(horn_label(suggestion[2]))
        update()

    def change_length(*_):
        nonlocal requested
        requested = None
        update()

    def choose_horns():
        nonlocal requested
        if not suggestion:
            return
        # The zero setting links both lengths. Keep the original die when
        # only the punch is shortened, including a manually fixed length.
        if not die_spin.value() and spin.value() != suggestion[0]:
            die_spin.setValue(spin.value())
        follow.setChecked(False)
        spin.setValue(suggestion[0])
        requested = suggestion
        update()

    def edit_station():
        from .operation_station import open_station
        if panel.session is not session or step not in session.controller.operation_steps:
            feedback.setText(tr("part_sequence_or_tooling_has_changed"))
            return
        seed = current
        if apply.isEnabled() and (selection() != original or current.punch is None or current.die is None):
            try:
                seed = build()
            except (ValueError, RuntimeError, TypeError, OSError) as exc:
                feedback.setText(tr_message(exc))
                return
        open_station(dialog, panel, step, seed, core, gui, qt)

    station_button.clicked.connect(edit_station)

    def commit(clear):
        if (panel.session is not session or panel.timer.isActive() or panel._task_progress_busy
                or step not in session.controller.operation_steps):
            feedback.setText(tr("part_sequence_or_tooling_has_changed"))
            return
        try:
            setup = None if clear else build()
            panel._set_operation_tooling(op, setup)
            if setup and setup.preview_clamp_minimum:
                panel.status.setText(op + " · " + tr("single_clamp_preview", count=setup.preview_clamp_minimum))
        except (ValueError, RuntimeError, TypeError, OSError) as exc:
            feedback.setText(tr_message(exc))
            return
        dialog.accept()

    punch_view.currentRowChanged.connect(refresh_horns)
    pickers[1][0].currentRowChanged.connect(update)
    spin.valueChanged.connect(change_length)
    follow.toggled.connect(change_length)
    die_spin.valueChanged.connect(update)
    reverse.toggled.connect(update)
    horns.clicked.connect(choose_horns)
    refresh_horns()
    apply.clicked.connect(lambda: commit(False))
    reset.clicked.connect(lambda: commit(True))
    cancel.clicked.connect(dialog.reject)
    embed(panel, dialog, title, "operation_tooling", add_close_button=False)

