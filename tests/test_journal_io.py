"""Desktop log durability, resource ownership and timing boundaries."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.core.kinematics2d import debug_journal as journal
from freecad.bendseq.ui import manual_sequence as manual


class JournalIO(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "journal.json"
        self.log = journal.DesktopDebugJournal(self.path, keep_open=True)
        self.addCleanup(self.log.close)

    def events(self):
        return json.loads(self.path.read_bytes())["events"]

    def test_readable_reuse_close_and_reopen(self):
        stream = self.log._stream
        with patch.object(journal.os, "fsync") as sync:
            self.log.emit("MANUAL_ORDER_COMPLETED", part="Деталь")
            self.assertEqual(self.events()[-1]["data"]["part"], "Деталь")
            sync.assert_not_called()
            for name in ("MANUAL_ORDER_ERROR", "UNHANDLED_PYTHON_EXCEPTION",
                         "MESH_SEQUENCE_RESULT", "PDF_EXPORT_COMPLETED"):
                self.assertTrue(self.log.emit(name))
            self.assertEqual(sync.call_count, 4)
        self.assertIs(stream, self.log._stream)
        self.log.close()
        self.assertTrue(stream.closed)
        self.assertFalse(self.log.emit("LATE"))
        journal.DesktopDebugJournal(self.path)
        self.assertEqual([x["sequence"] for x in self.events()], list(range(1, 8)))

    def test_short_write_then_retry(self):
        stream = self.log._stream
        proxy = self.log._stream = Mock(wraps=stream)
        def write(data):
            return stream.write(data if len(data) <= 4 else data[:20])
        proxy.write.side_effect = write
        self.assertFalse(self.log.emit("PARTIAL"))
        self.assertEqual(len(self.events()), 1)
        self.assertTrue(self.log.emit("RETRY"))
        self.assertEqual(self.events()[-1]["sequence"], 2)

    def test_concurrent_events(self):
        with ThreadPoolExecutor(4) as pool:
            self.assertTrue(all(pool.map(self.log.emit, map(str, range(100)))))
        self.assertEqual([x["sequence"] for x in self.events()], list(range(1, 102)))

    def test_checkpoint_cost_is_separate(self):
        panel = manual.manual_sequence_mixin(None, None)()
        panel._closing = False
        panel._qt_is_valid = lambda _: True
        panel._qt_debug_state = lambda: {}
        def apply(prefix, checkpoint):
            checkpoint("draw_flat_pattern")
            return True
        panel._apply_manual_order_steps = apply
        with patch.object(manual, "is_debug_log_enabled", return_value=True), \
                patch.object(manual, "_desktop_debug_event", self.log.emit), \
                patch.object(manual.time, "perf_counter", side_effect=[0, .001, .003, .008, .012, .015]):
            panel._apply_manual_order(("B02",))
        data = self.events()[-1]["data"]
        self.assertEqual(data["stage_ms"], {"set_bend_order": 5, "draw_flat_pattern": 3})
        self.assertEqual(data["checkpoint_log_ms"], 6)
        self.assertEqual(data["elapsed_ms"], 15)
