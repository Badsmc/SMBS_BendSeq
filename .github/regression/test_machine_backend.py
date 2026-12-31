"""Exercise the same bound commands across machine switches, without Qt."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, call, patch

from freecad.bendseq.commands.machine_backend import backend, machine_action


class MachineBackend(TestCase):
    def test_connections_resolve_at_call_time(self):
        class Panel:
            @machine_action
            def play_all(self):
                return "press"

            @machine_action
            def _edit_operation_tooling(self, op):
                return op

        panel = Panel()
        play, edit = panel.play_all, panel._edit_operation_tooling
        self.assertEqual(play(), "press")
        m = panel._folding_mode = Mock(index=2)
        m.play.return_value = "folding"
        self.assertEqual(play(), "folding")
        edit(op="B04")
        m.edit_layout.assert_called_once_with("B04")
        backend(panel).next_step()
        m.select.assert_called_once_with(3)
        backend(panel)._run_auto_tooling()
        backend(panel)._run_mesh_sequence_check()
        self.assertEqual(m.check.call_args_list, [call(True), call(False)])
        panel._folding_mode = None
        self.assertEqual(play(), "press")
        self.assertEqual(edit("B04"), "B04")

    def test_incomplete_adapter_is_rejected(self):
        def missing(panel):
            pass
        with self.assertRaises(TypeError):
            machine_action(missing)

    def test_program_is_scoped_to_active_machine(self):
        from test_folding_brake import session, FoldingProfile, candidates, bound
        panel = NS(session=session())
        with patch("freecad.bendseq.bcode.workspace.current", return_value="press") as capture:
            self.assertEqual(backend(panel).program(), "press")
            profile = FoldingProfile()
            layouts = {"B01":next(candidates(profile, 100.))}
            panel._folding_mode = NS(session=panel.session, profile=profile, layouts=layouts,
                                     virtual=False, name="Manual", pending={})
            manual = backend(panel)
            self.assertEqual(bound(panel.session, manual.program()), (profile, layouts))
            self.assertEqual(manual.tooling("B01"), layouts["B01"])
            capture.assert_called_once_with(panel)
