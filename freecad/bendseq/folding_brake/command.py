"""Switch the existing workspace between press and folding machines."""
from ..ui.localization import tr


class FoldingBrakeCommand:
    def GetResources(self):
        from ..icon_theme import icon_path
        return dict(Pixmap=str(icon_path("btn_folding_brake.svg")),
                    MenuText=tr("folding_title"),ToolTip=tr("folding_tip"))

    def IsActive(self):
        from ..commands.workspace_commands import _has_loaded_part
        return _has_loaded_part()

    def Activated(self):
        from ..commands.workspace_commands import _loaded_workspace
        from ..commands.workspace_runtime import _qt
        from ..ui.program_window import draft_notice
        panel=_loaded_workspace()
        if panel is None:return
        core,gui,qt=_qt()
        if (panel._task_progress_busy or panel._manual_selection_enabled or draft_notice(panel)):
            qt.QMessageBox.warning(panel,tr("folding_title"),tr("draft_program"))
            return
        try:
            if panel.playing:panel.pause()
            mode=vars(panel).get("_folding_mode")
            if mode is not None:
                mode.show_simulation()
            else:
                from .workspace import FoldingWorkspace
                mode=FoldingWorkspace(panel,core,gui,qt)
                panel._machine_mode="folding"
                mode.start()
                machine_ready(panel,True)
        except (RuntimeError,ValueError,TypeError,AttributeError,OSError) as exc:
            qt.QMessageBox.warning(panel,tr("folding_title"),str(exc))


def machine_ready(panel,ready):
    panel._set_playback_controls_enabled(ready)
    for name in ("operations","_page_simulation","_page_tooling","_sequence_strip"):
        widget=getattr(panel,name,None)
        if widget is not None:widget.setEnabled(ready)


class CNCBrakeCommand:
    """Select the original CNC brake; discard no press data or user sequence."""
    def GetResources(self):
        from ..icon_theme import icon_path
        return dict(Pixmap=str(icon_path("gui_workbench.svg")),MenuText=tr("cnc_brake"),ToolTip=tr("cnc_brake"))

    def IsActive(self):
        from ..commands.workspace_commands import _has_loaded_part
        return _has_loaded_part()

    def Activated(self):
        from ..commands.workspace_commands import _loaded_workspace,PressBrake2DCommand
        panel=_loaded_workspace()
        if panel is None or panel._task_progress_busy or panel._manual_selection_enabled:return
        if panel.playing:panel.pause()
        mode=vars(panel).get("_folding_mode")
        previous_mode=getattr(panel,"_machine_mode",None)
        if mode is not None:
            from ..ui.program_window import confirm_discard_draft
            if not confirm_discard_draft(panel) or not mode.exit(redraw=False):return
        panel._machine_mode="cnc"
        from ..core.kinematics2d.developer_debug_log import debug_event
        debug_event("MACHINE_MODE_CHANGED",machine_mode="CNC",previous_mode=previous_mode)
        if previous_mode is None:panel.status.setText(tr("cnc_brake")+" · "+tr("not_checked"))
        panel._task_page_titles[panel._page_simulation]=tr("simulation")+" · "+tr("cnc_brake")
        panel._coin_fold_mesh_key=None
        panel._populate_operations()
        panel.session.controller.speed_deg_per_sec=float(panel.cycle_config.bend_rate_deg_s)
        panel._ensure_press_cycle_controller()
        panel._configure_for_active_bend()
        panel._update_tooling_status_label()
        machine_ready(panel,True)
        panel._sync_collision_view_button()
        PressBrake2DCommand().Activated()
