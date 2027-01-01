"""One dispatch boundary for the operation editor and machine commands.

The CNC implementation of each action stays with its existing controller.
Another adapter implements the same methods. Resolve at call time because Qt
connections survive switching machines, reopening parts and closing a panel.
No GUI or geometry dependencies at import time.
"""
from functools import wraps


class Press:
    key = "cnc"
    mode = None
    supports_backgauge = supports_search = supports_press_info = True

    def __init__(self, panel):
        self.panel = panel

    def program(self):
        from ..bcode.workspace import current
        return current(self.panel)

    def frames(self, index, outgoing):
        from .transfer_review import _press_frames
        return _press_frames(self.panel, index, outgoing)

    def tooling(self, key):
        p = self.panel
        row = p._station_tools().get(key, p.tooling_setup)
        return row if row and row.punch and row.die else None

    def validate_copy(self, step, row):
        from math import dist
        from ..ui.operation_tooling import operation_setup
        p = self.panel
        length = dist(*p.session.fold_state.bends[step.bend_id].axis_xyz)
        return operation_setup(p.tooling_setup, row.punch, row.die, length,
                               clamps=p._virtual_clamps())

    def apply_copies(self, updates, history):
        self.panel._set_operation_setups(updates)


class Folding:
    key = "folding"
    supports_backgauge = supports_search = supports_press_info = False

    def __init__(self, mode, panel=None):
        self.mode = mode
        self.panel = panel

    def program(self):
        from ..folding_brake.program import generate
        m = self.mode
        from ..bcode.review_history import folding_archive
        program = generate(m.session, m.name, m.profile, m.layouts, virtual=m.virtual,
                           pending=m.pending)
        return folding_archive(program,m)

    def frames(self, index, outgoing):
        from ..folding_brake.geometry import Geometry
        from ..folding_brake.kinematics import cycle, phase_fraction
        from .transfer_review import _frame
        mode = self.mode
        session = self.panel.session
        steps = session.controller.operation_steps
        key = steps[index].operation_id
        layout = mode.layouts.get(key)
        if layout is None:
            raise ValueError(key + " · unassigned")
        g = Geometry(session, steps, index, mode.profile, layout, prior_layouts=mode.layouts)
        step = getattr(getattr(mode,"collision_settings",None),"step_deg",5.)
        report = getattr(mode,"reports",{}).get(key)
        # A hit or timeout may leave only a prefix. It is valid for replay,
        # never as a replacement for the release or loading endpoint.
        poses = getattr(report,"poses",()) if outgoing is None else ()
        if not poses:
            poses = cycle(g.start,g.target,mode.profile.clamp_opening_mm,step)
        for i,pose in enumerate(poses):
            if outgoing is not None and i!=(len(poses)-1 if outgoing else 0):
                continue
            sheet,machine = g.collision_at(pose)
            frame = _frame(sheet,machine,g.state,g.pose_transform,session.fixed_panel)
            frame.angle = pose.angle_deg
            yield pose.phase,phase_fraction(pose,g.start,g.target,mode.profile.clamp_opening_mm),frame

    def tooling(self, key):
        return self.mode.layouts.get(key)

    def validate_copy(self, step, row):
        from ..folding_brake.segments import validate_layout
        from ..folding_brake.kinematics import bend_length
        m = self.mode
        return validate_layout(m.profile, row, bend_length(m.session, step.bend_id))

    def apply_copies(self, updates, history):
        m = self.mode
        history.remember()
        for i, step in enumerate(m.steps):
            key = step.operation_id
            if key in updates:
                prior = m.layouts.get(key)
                m.layouts[key] = updates[key]
                m.pending.pop(key, None)
                m.invalidate(i, prior)
        m.select(m.index)
        m.save(quiet=True)

    def simulate_manual_order_unverified(self, *, autoplay=True, show_controls=True):
        return self.mode.play() if autoplay else self.mode.select(0)

    def _configure_for_active_bend(self, *, angle_only=False):
        return self.mode.sync_from_session()

    def _on_slider_changed(self, slider_val):
        return self.mode.seek(slider_val)

    def set_angle(self, signed_angle_deg):
        return self.mode.set_angle(signed_angle_deg)

    def reset(self):
        return self.mode.select(0)

    def play_all(self):
        return self.mode.play()

    resume = play_all

    def pause(self):
        return self.mode.pause()

    def _toggle_play_pause(self):
        return self.mode.toggle()

    def next_step(self):
        return self.mode.select(self.mode.index + 1)

    def previous_step(self):
        return self.mode.select(self.mode.index - 1)

    def advance(self):
        return self.mode.advance()

    def _stop_timer(self):
        return self.mode.pause(render=False)

    def _sync_playback_buttons(self):
        return self.mode.controls()

    def _run_auto_tooling(self):
        return self.mode.check(True)

    def _run_mesh_sequence_check(self, *, reference=False):
        return self.mode.check(False,reference=True) if reference else self.mode.check(False)

    def _edit_operation_tooling(self, op):
        return self.mode.edit_layout(op)

    def _sync_collision_view_button(self):
        return self.mode.collision_button()

    def _show_next_mesh_collision(self):
        return self.mode.show_collision()

    def _save_bend_instructions_pdf(self):
        return self.mode.export_pdf()

    def _update_operations_visual_state(self):
        return self.mode.refresh_table()

    def open_tooling_settings_dialog(self):
        return self.mode.show_tooling()

    def open_full_tooling_library(self):
        return self.mode.open_library()

    def _ensure_press_cycle_controller(self):
        # The folding cycle and the punch selector own these controls.
        return None

    _update_tooling_status_label = _ensure_press_cycle_controller
    _sync_tooling_to_active_bend = _ensure_press_cycle_controller

    def _show_operation_orientation_menu(self, pos):
        return None


def backend(panel):
    mode = vars(panel).get("_folding_mode") if panel is not None else None
    return Press(panel) if mode is None else Folding(mode, panel)


def machine_action(press):
    """Keep zero-argument Qt slots zero-argument (clicked can supply a bool)."""
    name = press.__name__
    if not hasattr(Folding, name):
        raise TypeError("Missing folding action: " + name)

    if press.__code__.co_argcount == 1:
        @wraps(press)
        def dispatch(panel, **kwargs):
            adapter = backend(panel)
            if isinstance(adapter, Press):
                return press(panel, **kwargs)
            return getattr(adapter, name)(**kwargs)
    else:
        @wraps(press)
        def dispatch(panel, *args, **kwargs):
            adapter = backend(panel)
            if isinstance(adapter, Press):
                return press(panel, *args, **kwargs)
            return getattr(adapter, name)(*args, **kwargs)
    return dispatch
