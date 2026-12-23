from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.commands import workspace_commands as commands


class SimulationFocus(TestCase):
    def test_simulation_opens_coin_without_redirecting_to_dirty_station(self):
        for native in (True, False):
            with self.subTest(native=native):
                panel = Mock()
                panel._preview_3d = NS(_native=native)
                panel._task_stack.currentIndex.return_value = 1
                panel._program_window.isVisible.return_value = True
                page = NS(dirty=True, session=panel.session)
                panel._program_pages = [page]
                with patch.object(commands, "_loaded_workspace", return_value=panel), \
                     patch.object(commands, "show_workspace_controls") as controls, \
                     patch("freecad.bendseq.ui.program_window.review_draft") as review:
                    commands.PressBrake2DCommand().Activated()
                review.assert_not_called()
                controls.assert_called_once_with(panel, tab=1)
                panel._program_window.close.assert_called_once_with()
                panel._open_coin_preview.assert_called_once_with()
                self.assertTrue(page.dirty)
                if native:
                    panel._mdi_window.show.assert_not_called()
                else:
                    panel._mdi_window.mdiArea().setActiveSubWindow.assert_called_once_with(panel._mdi_window)

    def test_mesh_runs_directly_with_clean_or_dirty_editor(self):
        from freecad.bendseq.commands.mesh_review import mesh_review_mixin
        panel = mesh_review_mixin(None, None, None, Mock(), Mock(), Mock())()
        panel.session = NS(controller=NS(operation_steps=["B01"]))
        page = NS(session=panel.session, dirty=False)
        panel._program_pages = [page]
        panel.timer = NS(isActive=lambda: False)
        panel._task_progress_busy = False
        panel._native_task_panel = None
        with patch.object(commands, "_loaded_workspace", return_value=panel), \
                patch("freecad.bendseq.commands.screen_job.start_screen_job") as start, \
                patch("freecad.bendseq.ui.program_window.open_program") as editor, \
                patch.object(panel, "_open_mesh_menu") as menu:
            for dirty in (False, True):
                page.dirty = dirty
                commands.MeshCheckCommand().Activated()
                self.assertEqual(start.call_args.args[-1], panel._mesh_check_steps)
                self.assertEqual(page.dirty, dirty)
            self.assertEqual(start.call_count, 2)
            panel._task_progress_busy = True
            commands.MeshCheckCommand().Activated()
            self.assertEqual(start.call_count, 2)
            editor.assert_not_called()
            menu.assert_not_called()

    def test_specialist_buttons_have_separate_handlers(self):
        panel = Mock()
        with patch.object(commands, "_loaded_workspace", return_value=panel):
            for command, method in (
                (commands.ToolingTabCommand, "open_tooling_settings_dialog"),
                (commands.AutoToolingCommand, "_run_auto_tooling"),
                (commands.ToolingPrioritiesCommand, "_open_tooling_priorities"),
                (commands.BendInstructionsPdfCommand, "_save_bend_instructions_pdf"),
                (commands.MeshCheckCommand, "_run_mesh_sequence_check"),
            ):
                panel.reset_mock()
                command().Activated()
                self.assertEqual(len(panel.method_calls), 1)
                getattr(panel, method).assert_called_once_with()

    def test_play_and_resume_keep_dirty_editor_in_background(self):
        from freecad.bendseq.commands.playback import (
            playback_mixin, CycleExecutionMode, PlaybackStatus)
        mixin = playback_mixin(100, Mock(), Mock(), Mock(), Mock())
        class Panel(mixin):
            def __getattr__(self, name):
                value = Mock()
                setattr(self, name, value)
                return value
        panel = Panel()
        panel._configure_for_active_bend = Mock()
        panel._start_motion_trace = Mock()
        panel._trace_event = Mock()
        panel.session = Mock(active_bend_id="B01")
        panel._machine_pose_fault = None
        panel.execution_mode = CycleExecutionMode.FULL_CYCLE
        panel._limited_preview_complete = lambda: False
        panel.timer.interval.return_value = 30
        panel.timer.isActive.return_value = False
        cycle = panel._ensure_press_cycle_controller.return_value
        page = NS(session=panel.session, dirty=True)
        panel._program_pages = [page]
        def playing():
            panel.session.playback_status = PlaybackStatus.PLAYING
        cycle.play_all.side_effect = cycle.resume.side_effect = playing
        with patch("freecad.bendseq.ui.program_window.review_draft") as review, \
                patch("freecad.bendseq.ui.program_window.open_program") as editor:
            panel.session.playback_status = None
            panel._toggle_play_pause()
            cycle.play_all.assert_called_once()
            panel.session.playback_status = PlaybackStatus.PAUSED
            panel._toggle_play_pause()
            cycle.resume.assert_called_once()
            self.assertEqual(panel._open_coin_preview.call_count, 2)
            review.assert_not_called()
            editor.assert_not_called()
            self.assertTrue(page.dirty)
