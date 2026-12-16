"""Run optional UI checks in clean processes so imports cannot leak across modes."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest


def run_panel(fast, debug):
    import tempfile
    from unittest.mock import patch
    import FreeCAD
    from freecad.bendseq import feature_flags as flags
    from freecad.bendseq.core.kinematics2d import developer_debug_log as log

    switches = {"fast-search": fast, "debug": debug}
    with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"SMBS_DEBUG_LOG_DIR": root}), \
            patch.object(flags, "_enabled", side_effect=switches.__getitem__):
        flags.is_debug_enabled.cache_clear()
        flags.is_fast_search_enabled.cache_clear()
        from freecad.bendseq.commands import pressbrake_2d as p
        _, _, widgets = p._qt()
        app = widgets.QApplication.instance() or widgets.QApplication([])
        assert log.set_debug_log_enabled(True) == debug
        try:
            panel = p._PreviewPanel(library_root=Path(root))
            try:
                assert hasattr(panel, "fast_save_template_btn") == fast
                assert ("FAST" in panel._task_result_buttons) == fast
                assert hasattr(panel, "trace_checkbox") == debug
                assert ("freecad.bendseq.commands.workspace_diagnostics" in sys.modules) == debug
                assert ("freecad.bendseq.core.kinematics2d.debug_journal" in sys.modules) == debug
                if not fast:
                    panel._save_operator_bend_template()
                    panel._run_fast_sequence_search()
                    panel._apply_fast_sequence_candidate(None, None, None, None, 0)
                assert "freecad.bendseq.commands.fast_sequence_dialog" not in sys.modules
                assert "freecad.bendseq.core.kinematics2d.fast_bend_templates" not in sys.modules
            finally:
                panel.close()
        finally:
            log.set_debug_log_enabled(False)
        assert bool(list(Path(root).glob("SMBS_debug*"))) == debug


class OptionalWorkspaceFeatures(unittest.TestCase):
    def test_feature_matrix(self):
        if not all(importlib.util.find_spec(m) for m in ("FreeCAD", "PySide", "pivy")):
            self.skipTest("Requires FreeCAD with PySide and Pivy")
        for fast in (0, 1):
            for debug in (0, 1):
                with self.subTest(fast=fast, debug=debug):
                    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
                    env.pop("PYTHONOPTIMIZE", None)
                    subprocess.run(
                        [sys.executable, "-c",
                         "import runpy,sys; runpy.run_path(sys.argv[1])['run_panel']("
                         "bool(int(sys.argv[2])),bool(int(sys.argv[3])))",
                         str(Path(__file__).resolve()), str(fast), str(debug)],
                        cwd=Path(__file__).resolve().parents[1], env=env, check=True, timeout=60,
                    )
