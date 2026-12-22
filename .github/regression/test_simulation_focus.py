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
