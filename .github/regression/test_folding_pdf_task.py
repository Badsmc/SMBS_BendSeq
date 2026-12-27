"""Native Qt path selection must be separate from Folding PDF generation."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.commands.workspace_runtime import _qt


class FoldingPdfTask(unittest.TestCase):
    def test_explicit_destination_and_repeated_open(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            core, gui, qt = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        app = qt.QApplication.instance() or qt.QApplication([])
        from freecad.bendseq.folding_brake import pdf_task

        panel = qt.QWidget()
        self.addCleanup(panel.close)
        panel.session = object()
        panel._task_progress_busy = False
        panel._manual_selection_enabled = False
        panel.timer = core.QTimer(panel)
        panel.status = qt.QLabel(panel)
        panel._apply_typed_manual_order = lambda: True
        mode = SimpleNamespace(panel=panel, session=panel.session, core=core, gui=gui,
                               qt=qt, busy=False, steps=(), profile=None, layouts={}, reports={},
                               rejected={"B01": "rejected automatic trial"},
                               name="example", sync_steps=Mock(), fail=Mock())
        panel._folding_mode = mode
        opened = {}

        def activate(_, key):
            return key in opened

        def embed(_, dialog, title, key):
            self.assertNotIn(key, opened)
            opened[key] = dialog

        with TemporaryDirectory() as tmp:
            initial = Path(tmp) / "default.pdf"
            target = Path(tmp) / "operator-selected.pdf"
            exporter = Mock(side_effect=lambda path, *_, **kw: Path(path).write_bytes(b"%PDF-1.4\nexample"))
            options = Mock()
            options.has_content.return_value = True
            with patch("freecad.bendseq.commands.workspace_windows.activate_task_dialog", activate), \
                 patch("freecad.bendseq.commands.workspace_windows.embed_task_dialog", embed), \
                 patch("freecad.bendseq.ui.bend_instructions_pdf.suggested_pdf_path", return_value=str(initial)), \
                 patch("freecad.bendseq.folding_brake.pdf_task.NativePreferences"), \
                 patch("freecad.bendseq.folding_brake.pdf_task.pdf_options", return_value=options), \
                 patch("freecad.bendseq.ui.program_window.review_draft", return_value=False), \
                 patch("freecad.bendseq.commands.collision_identity.verify_source"), \
                 patch("freecad.bendseq.folding_brake.report.export", exporter), \
                 patch("freecad.bendseq.folding_brake.diagnostics.enabled", return_value=False):
                pdf_task.show_folding_pdf_task(mode)
                dialog = opened[pdf_task.KEY]
                pdf_task.show_folding_pdf_task(mode)
                self.assertIs(opened[pdf_task.KEY], dialog)
                exporter.assert_not_called()
                path = dialog.findChild(qt.QLineEdit, "SMBS_FoldingPdfPath")
                choose = dialog.findChild(qt.QPushButton, "SMBS_FoldingPdfChoose")
                generate = dialog.findChild(qt.QPushButton, "SMBS_FoldingPdfGenerate")
                self.assertEqual(path.text(), str(initial.with_name("default - folding.pdf")))
                with patch.object(qt.QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                    choose.click()
                self.assertEqual(path.text(), str(target))
                exporter.assert_not_called()
                self.assertFalse(target.exists())
                generate.click()
                exporter.assert_called_once()
                self.assertEqual(Path(exporter.call_args.args[0]), target)
                self.assertEqual(exporter.call_args.kwargs["rejected"], mode.rejected)
                self.assertTrue(target.exists())
                # Confirmation applies only to the same existing path.
                generate.click()
                exporter.assert_called_once()
                generate.click()
                self.assertEqual(exporter.call_count, 2)
                panel._folding_mode = None
                generate.click()
                self.assertEqual(exporter.call_count, 2)
        self.assertFalse(mode.fail.called)
        self.assertIsNotNone(app)
