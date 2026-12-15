import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from freecad.bendseq import feature_flags as flags
from freecad.bendseq.core.kinematics2d import developer_debug_log as log


class DebugSwitchTest(unittest.TestCase):
    def test_missing_invalid_false_and_true(self):
        self.addCleanup(flags.is_debug_enabled.cache_clear)
        with TemporaryDirectory() as root, patch.object(
            flags, "__file__", str(Path(root, "freecad/bendseq/feature_flags.py"))
        ):
            for value in (None, "invalid", "false", "true"):
                if value:
                    Path(root, "settings.ini").write_text(
                        "[Features]\nfast-search=true\ndebug=" + value, encoding="utf-8-sig")
                flags.is_debug_enabled.cache_clear()
                self.assertEqual(flags.is_debug_enabled(), value == "true")

    def test_master_switch_blocks_writer_and_global_hooks(self):
        with patch.object(log, "is_debug_enabled", return_value=False), \
                patch.object(log, "DesktopDebugJournal") as journal, \
                patch.object(log, "faulthandler") as faults:
            self.assertFalse(log.set_debug_log_enabled(True))
            self.assertIsNone(log.get_debug_journal())
            self.assertFalse(log.debug_event("OFF"))
            journal.assert_not_called()
            faults.enable.assert_not_called()
            faults.disable.assert_not_called()

    def test_explicit_debug_writes_and_stops(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {"SMBS_DEBUG_LOG_DIR": root}), \
                patch.object(log, "is_debug_enabled", return_value=True), \
                patch.object(log, "faulthandler") as faults:
            faults.is_enabled.return_value = False
            try:
                self.assertTrue(log.set_debug_log_enabled(True))
                faults.enable.assert_called_once()
                log.debug_event("TEST_ENABLED")
                path = log.get_debug_journal().path
                self.assertIn("TEST_ENABLED", path.read_text())
            finally:
                log.set_debug_log_enabled(False)
            faults.disable.assert_called_once()
            before = path.read_bytes()
            log.debug_event("TEST_DISABLED")
            self.assertEqual(before, path.read_bytes())
