"""Both machine families use the same CNC-style profile manager."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from dataclasses import replace

from freecad.bendseq.commands.workspace_runtime import _qt
from freecad.bendseq.commands.machine_profile_catalog import Catalogue, MachineProfilesCommand, profile_dialog
from freecad.bendseq.folding_brake.models.reference import profile, REFERENCE_NAME


class FoldingProfileTask(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        try:self.core,self.gui,self.qt=_qt()
        except ImportError as exc:self.skipTest(str(exc))
        self.app=self.qt.QApplication.instance() or self.qt.QApplication([])
        self.panel=self.qt.QWidget()
        self.addCleanup(self.panel.close)
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.catalogue=Catalogue(Path(temp.name)/"profiles.json",folding=True)
        self.first=replace(profile(),min_grip_mm=11.)
        self.second=replace(profile(),min_grip_mm=12.)
        self.catalogue.save("First",self.first.record())
        self.catalogue.save("Second",self.second.record())
        self.mode=SimpleNamespace(panel=self.panel,qt=self.qt,core=self.core,
            catalogue=self.catalogue,name="First",profile=self.first,pause=Mock(),busy=False,diagnostic=Mock())
        def apply(name,p):
            self.mode.name,self.mode.profile=name,p
        self.mode._apply_profile=Mock(side_effect=apply)
        self.mode.display_name=lambda:self.mode.name
        self.panel._folding_mode=self.mode
        self.panel._task_progress_busy=False
        self.panel._manual_selection_enabled=False
        self.panel.session=object()

    def find(self,dialog,name,widget=None):
        return dialog.findChild(widget or self.qt.QPushButton,"SMBS_MachineProfile"+name)

    def test_explicit_apply_and_read_only_reference(self):
        dialog=profile_dialog(self.panel,self.qt,folding_mode=self.mode)
        self.addCleanup(dialog.close)
        combo=self.find(dialog,"Selection",self.qt.QComboBox)
        apply=self.find(dialog,"Apply")
        delete=self.find(dialog,"Delete")
        edit=self.find(dialog,"Edit")
        self.assertEqual(combo.currentText(),"First")
        self.assertFalse(apply.isEnabled())
        combo.setCurrentIndex(0)
        self.assertFalse(edit.isEnabled());self.assertFalse(delete.isEnabled())
        combo.setCurrentIndex(combo.findText("Second"))
        self.mode._apply_profile.assert_not_called()
        self.assertEqual(self.mode.name,"First")
        self.assertTrue(apply.isEnabled())
        apply.click()
        self.mode._apply_profile.assert_called_once_with("Second",self.second)
        self.assertEqual(dialog.result(),self.qt.QDialog.Accepted)

    def test_save_edit_delete_are_catalogue_only(self):
        qt=self.qt
        dlg=profile_dialog(self.panel,qt,folding_mode=self.mode)
        self.addCleanup(dlg.close)
        combo=self.find(dlg,"Selection",qt.QComboBox)
        changed=replace(self.first,min_grip_mm=13.)
        with patch.object(qt.QInputDialog,"getText",return_value=("Third",True)),\
             patch("freecad.bendseq.folding_brake.profile_editor.edit_record",return_value=changed.record()):
            self.find(dlg,"Save").click()
        self.assertEqual(self.catalogue.read()["Third"],changed.record())
        self.assertEqual(combo.currentText(),"Third")
        self.mode._apply_profile.assert_not_called()
        with patch("freecad.bendseq.folding_brake.profile_editor.edit_record",return_value=self.second.record()):
            self.find(dlg,"Edit").click()
        self.assertEqual(self.catalogue.read()["Third"],self.second.record())
        with patch.object(qt.QMessageBox,"question",return_value=qt.QMessageBox.Yes):
            self.find(dlg,"Delete").click()
        self.assertNotIn("Third",self.catalogue.read())
        self.assertFalse(self.catalogue.press_path.exists())
        self.assertEqual(self.mode.profile,self.first)
        self.mode._apply_profile.assert_not_called()

    def test_command_routes_to_common_manager(self):
        with patch("freecad.bendseq.commands.workspace_commands._loaded_workspace",return_value=self.panel),\
             patch("freecad.bendseq.commands.machine_profile_catalog.show") as show:
            MachineProfilesCommand().Activated()
            show.assert_called_once_with(self.panel,self.qt,folding_mode=self.mode)

    def test_native_editor_tabs_and_detached_fields(self):
        from freecad.bendseq.folding_brake.profile_editor import edit_record
        errors=[]
        def save():
            dlg=self.app.activeModalWidget()
            try:
                tabs=dlg.findChild(self.qt.QTabWidget)
                self.assertEqual(tabs.count(),4)
                field=dlg.findChild(self.qt.QLineEdit,"SMBS_FoldingProfile_width_mm")
                self.assertTrue(field.isReadOnly())
                dlg.findChild(self.qt.QLineEdit,"SMBS_FoldingProfile_min_grip_mm").setText("14.5")
                dlg.findChild(self.qt.QDialogButtonBox).button(self.qt.QDialogButtonBox.Save).click()
            except Exception as exc:
                errors.append(exc)
                dlg.reject()
        self.core.QTimer.singleShot(0,save)
        result=edit_record(self.panel,self.qt,self.first.record())
        self.assertFalse(errors)
        self.assertEqual(result["geometry"]["min_grip_mm"],14.5)
        self.assertEqual(self.first.min_grip_mm,11.)
