"""One manual punch profile for the current committed folding sequence."""
from dataclasses import replace

from ..ui.localization import tr
from .kinematics import bend_length
from .segments import candidates, validate_layout


def assignments(mode):
    return {**mode.pending, **{key:row.tool for key,row in mode.layouts.items()}}


def common_layouts(mode, tools, virtual):
    """Keep good rows and remember the selected profile on uncovered bends."""
    proposed, missing, defaults = {}, {}, {}
    for step in mode.steps:
        key = step.operation_id
        if key not in tools:
            continue
        tool = tools[key]
        old = mode.layouts.get(key)
        length = bend_length(mode.session, step.bend_id)
        if old is not None:
            try:
                proposed[key] = validate_layout(mode.profile, replace(old, tool=tool, virtual=virtual), length)
                continue
            except ValueError:
                pass
        opposite = old.opposite if old else False
        cache_key = (length, opposite, id(tool))
        if cache_key not in defaults:
            defaults[cache_key] = next(
                candidates(mode.profile, length, opposite, tool=tool, virtual=virtual), None)
        choice = defaults[cache_key]
        if choice is None:
            missing[key] = tool
            continue
        if old is not None:
            shift = old.part_x_mm - choice.part_x_mm
            try:
                choice = validate_layout(mode.profile, replace(
                    choice, start_x_mm=choice.start_x_mm + shift, part_x_mm=old.part_x_mm), length)
            except ValueError:
                # The new row fits only when recentered.
                pass
        proposed[key] = choice
    return proposed, missing


def punch_selector(mode):
    W, panel = mode.qt, mode.panel

    class PunchSelector(W.QComboBox):
        def __init__(self):
            super().__init__(panel._page_tooling)
            self.setObjectName("SMBS_FoldingPunchProfile")
            self.setAccessibleName(tr("punch"))
            self.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            self.setMinimumContentsLength(12)
            self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
            self.profiles = []
            self.activated.connect(self.choose)

        def wheelEvent(self, event):
            # Scrolling the Tasks pane must not change the whole program.
            event.ignore()

        def showEvent(self, event):
            self.reload()
            super().showEvent(event)

        def showPopup(self):
            self.reload()
            if self.count():
                super().showPopup()

        def reload(self):
            old = self.blockSignals(True)
            try:
                mode.ignore_quantity.setChecked(mode.virtual)
                self.clear()
                self.profiles = []
                tools = sorted(mode.tool_library.read().values(), key=lambda t: t.name.casefold())
                self.profiles = [None, *tools]
                for tool in self.profiles:
                    self.addItem(mode.tool_name(tool))
                self.setPlaceholderText(tr("punch"))
                assigned = assignments(mode)
                index = -1
                if assigned and len(assigned) == len(mode.steps):
                    current = next(iter(assigned.values()))
                    if any(tool != current for tool in assigned.values()):
                        self.setCurrentIndex(-1)
                        return
                    if current not in self.profiles:
                        self.profiles.append(current)
                        self.addItem(current.name + " · " + tr("folding_embedded_profile"))
                    index = self.profiles.index(current)
                self.setCurrentIndex(index)
            except (ValueError, OSError) as exc:
                mode.fail(exc)
            finally:
                self.blockSignals(old)

        def choose(self, index):
            if panel._folding_mode is not mode or not 0 <= index < len(self.profiles):
                return
            self.apply(self.profiles[index])

        def toggle_quantity(self, checked):
            if panel._folding_mode is mode:
                self.apply(virtual=checked)

        def apply(self, tool=None, *, virtual=None, stock_updates=None):
            try:
                if mode.busy or panel.playing or panel._task_progress_busy or panel._manual_selection_enabled:
                    panel.status.setText(tr("finish_edit"))
                    return
                mode.sync_steps()
                if not mode.steps:
                    panel.status.setText(tr("there_are_no_bends_to_simulate"))
                    return
                from ..commands.collision_identity import verify_source
                verify_source(panel)
                if virtual is None:
                    virtual = mode.virtual
                    tools = {step.operation_id: tool for step in mode.steps}
                else:
                    tools = assignments(mode)
                    if stock_updates:
                        from .tool_library_task import updated_inventory
                        tools = {key: updated_inventory(active, stock_updates)
                                 for key, active in tools.items()}
                proposed, missing = common_layouts(mode, tools, virtual)
                if (proposed, missing, virtual) == (mode.layouts, mode.pending, mode.virtual):
                    return
                mode.layouts, mode.pending, mode.virtual = proposed, missing, virtual
                from .diagnostics import enabled
                if enabled():
                    mode.diagnostic("SEGMENTS_UPDATED", virtual=virtual,
                                    assigned={key: row.lengths_mm for key, row in proposed.items()},
                                    missing=list(missing))
                mode.invalidate()
                mode.select(mode.index)
                saved = mode.save(quiet=True)
                if saved:
                    messages = [tr("not_checked")]
                else:
                    messages = [tr("folding_preserved") if mode.protected_snapshot else panel.status.text()]
                if virtual:
                    messages.append(tr("folding_finding_virtual_tooling"))
                messages.extend(f"⚠ {key} · "+tr("folding_finding_no_fingers") for key in missing)
                panel.status.setText("\n".join(messages))
            except (ValueError, TypeError, RuntimeError, OSError) as exc:
                mode.fail(exc)
            finally:
                self.reload()

    return PunchSelector()
