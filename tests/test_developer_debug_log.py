import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from freecad.bendseq.core.kinematics2d.developer_debug_log import BendSeqDebugJournal


class BendSeqDebugLogTest(unittest.TestCase):
    def test_default_journal_uses_the_user_logs_directory(self):
        with TemporaryDirectory() as tmp:
            expected = Path(tmp) / "logs"
            with mock.patch("freecad.bendseq.paths.logs", return_value=expected):
                journal = BendSeqDebugJournal()
            self.assertEqual(journal.path, expected / "SMBS_debug_log.json")
            self.assertTrue(journal.path.is_file())
            self.assertEqual(json.loads(journal.path.read_text(encoding="utf-8"))["schema_version"],
                             "bendseq.local_developer_debug.v2")

    def test_oversized_previous_log_is_rotated_before_new_session(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SMBS_debug_log.json"
            path.write_text('{"previous":"session"}' * 8, encoding="utf-8")
            journal = BendSeqDebugJournal(path, max_bytes=8, backup_count=2)
            rotated = list(Path(tmp).glob("SMBS_debug_log.*.json"))
            self.assertEqual(len(rotated), 1)
            self.assertTrue(rotated[0].is_file())
            self.assertTrue(journal.path.is_file())
            self.assertEqual(json.loads(journal.path.read_text(encoding="utf-8"))["schema_version"],
                             "bendseq.local_developer_debug.v2")


if __name__ == "__main__":
    unittest.main()
