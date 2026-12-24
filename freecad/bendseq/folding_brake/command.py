"""Lazy command registration adapter; the native press dialog is unchanged."""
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
        if (panel._task_progress_busy or panel.playing or panel._manual_selection_enabled
                or draft_notice(panel)):
            qt.QMessageBox.warning(panel,tr("folding_title"),tr("draft_program"))
            return
        from .dialog import create
        try:
            dlg=create(panel,core,gui,qt)
            try:(getattr(dlg,"exec",None) or dlg.exec_)()
            finally:dlg.deleteLater()
        except (RuntimeError,ValueError,TypeError,AttributeError,OSError) as exc:
            qt.QMessageBox.warning(panel,tr("folding_title"),str(exc))
