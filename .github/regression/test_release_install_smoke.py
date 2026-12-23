"""Install the clean archive into an isolated synthetic Mod directory."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
from unittest import TestCase
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]


class CleanInstall(TestCase):
    def test_isolated_archive_startup_stays_light_with_default_diagnostics(self):
        if not (ROOT/".git").exists() or not shutil.which("git"):
            self.skipTest("requires a Git checkout")
        raw=subprocess.check_output(["git","archive","--format=zip","HEAD"],cwd=ROOT)
        # Keep a generous 5 MiB runtime ZIP budget; optional models are downloads.
        self.assertLess(len(raw),5*2**20)
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"Mod"/"BendSeq"
            target.mkdir(parents=True)
            with ZipFile(BytesIO(raw)) as z:
                self.assertIsNone(z.testzip())
                self.assertFalse(any(n.startswith((".github/","tests/","scripts/","tools/","demo/")) for n in z.namelist()))
                z.extractall(target)
            xml=ET.parse(target/"package.xml").getroot()
            maintainer=xml.find("{https://wiki.freecad.org/Package_Metadata}maintainer")
            self.assertRegex(maintainer.get("email",""),r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
            self.assertNotIn("noreply",maintainer.get("email","").lower())
            code=r"""
import sys, types, pathlib, importlib
from unittest.mock import patch
app=types.ModuleType("FreeCAD")
app.Metadata=lambda path: types.SimpleNamespace(supportsCurrentFreeCAD=lambda:True)
app.ConfigGet=lambda key:""
app.ActiveDocument=types.SimpleNamespace(Name="OrdinaryFCStd")
app.ParamGet=lambda key: types.SimpleNamespace(GetString=lambda *a:"English",
                                               GetBool=lambda *a:True)
gui=types.ModuleType("FreeCADGui")
gui.Workbench=object
commands={}
registered=[]
prefs=[]
gui.listWorkbenches=lambda: {"SMBSWorkbench":True} if registered else {}
gui.addWorkbench=registered.append
gui.addIconPath=lambda path: None
gui.addLanguagePath=lambda path:None
gui.updateLocale=lambda:None
gui.addPreferencePage=lambda page,group:prefs.append(page)
gui.listCommands=lambda:list(commands)
gui.addCommand=lambda key,cmd:commands.setdefault(key,cmd)
qt=types.ModuleType("PySide")
qt.QtCore=types.SimpleNamespace(QTimer=types.SimpleNamespace(singleShot=lambda _,fn:fn()))
sys.modules.update(FreeCAD=app,FreeCADGui=gui,PySide=qt)
exec(pathlib.Path("Init.py").read_text(),{})
exec(pathlib.Path("InitGui.py").read_text(),{})
modern=importlib.import_module("freecad.bendseq.init_gui")
assert len(registered)==1 and len(prefs)==4
wb=modern.workbench
wb.register_commands()
with patch.object(wb,"_show_manufacturing_disclaimer"):
    registered[0].Activated()
    for _ in range(10):
        for command in commands.values():
            command.IsActive()
    registered[0].Deactivated()
assert not wb.is_debug_enabled()
assert "freecad.bendseq.commands.pressbrake_2d" not in sys.modules
assert "freecad.bendseq.integration.dxf_manual" not in sys.modules
assert "freecad.bendseq.ui.lifecycle_debug" not in sys.modules
assert "freecad.bendseq.core.kinematics2d.debug_journal" not in sys.modules
assert "freecad.bendseq.core.kinematics2d.mesh_sequence_screen" not in sys.modules
assert pathlib.Path(wb.__file__).is_relative_to(pathlib.Path.cwd())
assert commands["SMBS_LoadPart"].IsActive()
assert not commands["SMBS_PressBrake2D"].IsActive()
"""
            subprocess.run([sys.executable,"-c",textwrap.dedent(code)],cwd=target,check=True)
