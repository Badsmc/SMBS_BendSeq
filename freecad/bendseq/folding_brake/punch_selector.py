"""One manual punch profile for the current committed folding sequence."""
from dataclasses import replace

from ..ui.localization import tr
from .kinematics import bend_length
from .segments import candidates, validate_layout


def common_layouts(mode, tool):
    """Prepare every assignment before touching the plan or collision results."""
    proposed = {}
    defaults = {}
    for step in mode.steps:
        key = step.operation_id
        old = mode.layouts.get(key)
        length = bend_length(mode.session, step.bend_id)
        if old is not None:
            try:
                proposed[key] = validate_layout(mode.profile, replace(old, tool=tool), length)
                continue
            except ValueError:
                # The previous sections are not available in this inventory.
                pass
        opposite = old.opposite if old else False
        try:
            if (length, opposite) not in defaults:
                defaults[length, opposite] = next(
                    candidates(mode.profile, length, opposite, tool=tool), None)
            choice = defaults[length, opposite]
            if choice is None:
                raise ValueError(tr("folding_finding_no_fingers"))
            if old is not None:
                # Keep the sheet at its previous station when the new row fits.
                shift = old.part_x_mm - choice.part_x_mm
                choice = validate_layout(mode.profile, replace(
                    choice, start_x_mm=choice.start_x_mm + shift, part_x_mm=old.part_x_mm), length)
            proposed[key] = choice
        except ValueError as exc:
            raise ValueError(f"{key} · {length:g} mm · {exc}") from exc
    return proposed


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
                self.clear()
                self.profiles = []
                tools = sorted(mode.tool_library.read().values(), key=lambda t: t.name.casefold())
                self.profiles = [None, *tools]
                for tool in self.profiles:
                    self.addItem(mode.tool_name(tool))
                self.setPlaceholderText(tr("punch"))
                assigned = [mode.layouts.get(op.operation_id) for op in mode.steps]
                index = -1
                if assigned and all(assigned) and all(row.tool == assigned[0].tool for row in assigned):
                    current = assigned[0].tool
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
                proposed = common_layouts(mode, self.profiles[index])
                if proposed == mode.layouts:
                    return
                mode.layouts = proposed
                mode.invalidate()
                mode.select(mode.index)
                if mode.save(quiet=True):
                    panel.status.setText(tr("not_checked"))
                elif mode.protected_snapshot:
                    panel.status.setText(tr("folding_preserved"))
            except (ValueError, TypeError, RuntimeError, OSError) as exc:
                mode.fail(exc)
            finally:
                self.reload()

    return PunchSelector()
