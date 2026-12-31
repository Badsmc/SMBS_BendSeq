"""Five-position controls for the active plan's shared operation costs."""
from ..commands.machine_backend import backend
from ..core.kinematics2d.operation_cost import OperationWeights
from .localization import tr, tr_message
from .native_preferences import save_operation_weights
from .pressbrake_theme import section_card, style_action


FACTORS = (.25, .5, 1., 2., 4.)
GROUPS = (
    ("tooling_ab652d22", (
        ("priority_punch", ("punch_change",)),
        ("priority_die", ("die_change",)),
        ("priority_mount", ("punch_remount",)),
        ("priority_station", ("shift_fixed", "shift_per_100_mm")),
    )),
    ("segments", (
        ("priority_edit", ("segment_edit", "punch_length_change_fixed", "punch_length_delta_per_100_mm",
                           "die_length_change_fixed", "die_length_delta_per_100_mm")),
        ("priority_move", ("segment_move",)),
    )),
    ("part", (
        ("priority_flip", ("flip",)),
        ("part_rotation", ("turn_fixed", "turn_per_90_deg")),
        ("priority_reach", ("operator_short_side_fixed", "operator_short_side_per_100_mm")),
    )),
    ("backgauge", (
        ("priority_depth", ("backgauge_move_fixed", "backgauge_move_per_100_mm")),
        ("priority_height", ("backgauge_height_change_fixed", "backgauge_height_change_per_10_mm")),
    )),
)
DEFAULTS = OperationWeights().to_dict()


def level(values, field):
    ratio = values.get(field, DEFAULTS[field]) / DEFAULTS[field]
    return min(range(1, 6), key=lambda n: abs(FACTORS[n-1] - ratio))


def adjusted(original, levels, *, reset=False):
    """Leave untouched legacy fine adjustments and machine tolerances intact."""
    result = dict(original)
    for _, rows in GROUPS:
        for key, fields in rows:
            n = levels[key]
            if not reset and n == level(original, fields[0]):
                continue
            for field in fields:
                result[field] = DEFAULTS[field] * FACTORS[n-1]
    return OperationWeights(**result).to_dict()


def priorities_dialog(panel, core, qt):
    session = panel.session
    folding = backend(panel).mode
    if folding is not None:
        from ..folding_brake.priorities import FIELDS, load_weights, save_weights
        original = load_weights()
    else:
        original = panel._operation_weights.copy()
    dialog = qt.QDialog(panel)
    layout = qt.QVBoxLayout(dialog)
    class Caption(qt.QLabel):
        def __init__(self, text):
            super().__init__(text)
            self.setWordWrap(True)
            self.setMinimumWidth(0)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            # TaskView scrolls at the page minimum. Reserve every wrapped line.
            self.setMinimumHeight(self.heightForWidth(max(1, self.width())))

    hint = Caption(tr("tooling_priorities_tip"))
    layout.addWidget(hint)
    sliders = {}

    class Steps(qt.QSlider):
        def wheelEvent(self, event):
            # Scrolling FreeCAD's task pane must not adjust a focused slider.
            event.ignore()

    for title, rows in GROUPS:
        card, body = section_card(core, qt, tr(title))
        layout.addWidget(card)
        grid = qt.QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)
        body.addLayout(grid)
        for i, (key, fields) in enumerate(rows):
            caption = tr(key)
            label = Caption(caption)
            grid.addWidget(label, 2*i, 0, 1, 2)
            slider = Steps(core.Qt.Horizontal)
            slider.setObjectName("SMBS_" + key)
            slider.setAccessibleName(caption)
            slider.setRange(1, 5)
            slider.setSingleStep(1)
            slider.setPageStep(1)
            slider.setTickInterval(1)
            slider.setTickPosition(qt.QSlider.TicksBelow)
            slider.setMinimumWidth(76)
            slider.setValue(level(original, fields[0]))
            active = folding is None or key in FIELDS
            label.setEnabled(active)
            slider.setEnabled(active)
            label.setBuddy(slider)
            grid.addWidget(slider, 2*i+1, 1)
            sliders[key] = slider
            for column, symbol, delta in ((0, "−", -1), (2, "+", 1)):
                button = qt.QToolButton()
                button.setEnabled(active)
                button.setText(symbol)
                button.setAccessibleName(caption + " " + symbol)
                button.clicked.connect(lambda checked=False, s=slider, step=delta: s.setValue(s.value()+step))
                grid.addWidget(button, 2*i+1, column, core.Qt.AlignCenter)
            value = qt.QLabel()
            value.setEnabled(active)
            def display(n, target=value):
                target.setText(f"{n}/5")
            display(slider.value())
            slider.valueChanged.connect(display)
            grid.addWidget(value, 2*i, 2, core.Qt.AlignCenter)

    reset_requested = False
    def reset():
        nonlocal reset_requested
        reset_requested = True
        for slider in sliders.values():
            if slider.isEnabled():slider.setValue(3)

    def apply():
        if panel.session is not session or backend(panel).mode is not folding:
            dialog.reject()
            return
        if panel._task_progress_busy:
            panel.status.setText(tr("stop_the_simulation_or_wait_for_the_check_to"))
            return
        values = {key: slider.value() for key, slider in sliders.items()}
        try:
            result = adjusted(original, values, reset=reset_requested)
            if folding is not None:
                save_weights(result)
                panel.status.setText(tr("priorities_applied"))
                dialog.accept()
                return
            saved = save_operation_weights(result, core)
        except (ValueError, OSError, RuntimeError) as exc:
            qt.QMessageBox.warning(dialog, tr("error"), tr_message(exc))
            return
        panel._operation_weights = saved.copy()
        # Opening a different FCStd restores that document's own weights if
        # present. A new part starts from these explicitly applied defaults.
        panel._default_operation_weights = saved.copy()
        panel.status.setText(tr("priorities_applied"))
        dialog.accept()

    actions = qt.QHBoxLayout()
    layout.addLayout(actions)
    for key, callback in (("reset", reset), ("cancel", dialog.reject), ("apply", apply)):
        button = style_action(qt.QPushButton(tr(key)), primary=key=="apply", compact=True)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        if key == "apply":
            layout.addWidget(button)
        else:
            actions.addWidget(button)
    layout.addStretch(1)
    from .pressbrake_theme import style_surface
    style_surface(qt, dialog)
    return dialog
