"""Native namespace, headless isolation and registration contracts."""
import ast
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NativeArchitectureTest(unittest.TestCase):
    def test_no_old_packages_or_runtime_path_mutations(self):
        self.assertFalse((ROOT / "freecad_smbs").exists())
        self.assertFalse((ROOT / "smbs_core").exists())
        self.assertFalse((ROOT / "freecad/__init__.py").exists())
        for file in (ROOT / "freecad/bendseq").rglob("*.py"):
            source = file.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                             else [node.module or ""])
                    self.assertFalse(any(n.startswith(("freecad_smbs", "smbs_core")) for n in names), str(file))
                if isinstance(node, ast.Call):
                    self.assertFalse(ast.unparse(node.func).startswith("sys.path."), str(file))

    def test_all_core_modules_import_without_gui_or_qt(self):
        code = '''
import importlib, pathlib, sys
for file in pathlib.Path("freecad/bendseq/core").rglob("*.py"):
    name = ".".join(file.with_suffix("").parts)
    if name.endswith(".__init__"):
        name = name[:-9]
    importlib.import_module(name)
assert not any(n.startswith(("FreeCADGui", "PySide", "PyQt", "pivy")) for n in sys.modules)
assert not any(n.startswith(("freecad_smbs", "smbs_core")) for n in sys.modules)
'''
        subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT, check=True)

    def test_gui_entrypoints_register_once_and_keep_command_ids(self):
        code = '''
import importlib, sys, types
from unittest.mock import patch
import freecad.bendseq
seen = []
commands = {}
preferences = []
gui = types.ModuleType("FreeCADGui")
gui.Workbench = object
gui.listWorkbenches = lambda: {"SMBSWorkbench": True} if seen else {}
gui.addWorkbench = lambda bench: seen.append(type(bench).__name__)
gui.addIconPath = lambda path: None
gui.addLanguagePath = lambda path: None
gui.updateLocale = lambda: None
gui.addPreferencePage = lambda page, group: preferences.append((page.__name__, group))
gui.listCommands = lambda: list(commands)
gui.addCommand = lambda key, cmd: commands.setdefault(key, cmd)
sys.modules["FreeCADGui"] = gui
with patch.object(freecad.bendseq, "enabled", return_value=True):
    exec(open("InitGui.py").read(), {})
    modern = importlib.import_module("freecad.bendseq.init_gui")
    importlib.reload(modern)
assert seen == ["SMBSWorkbench"], seen
assert preferences == [(name, "BendSeq") for name in
    ("GeneralPreferences", "SimulationPreferences", "CollisionPreferences", "PdfPreferences")], preferences
wb = modern.workbench
wb.register_commands()
wb.register_commands()
assert "freecad.bendseq.commands.pressbrake_2d" not in sys.modules
assert "freecad.bendseq.integration.dxf_manual" not in sys.modules
assert commands["SMBS_AutoTooling"].GetResources()["MenuText"]
assert commands["SMBS_LoadPart"].IsActive()
assert not commands["SMBS_PressBrake2D"].IsActive()
for name in ("SMBS_AutoTooling", "SMBS_ToolingTab", "SMBS_ToolLayout",
             "SMBS_MeshCheck", "SMBS_BendInstructionsPdf", "SMBS_MachineProfiles", "SMBS_FoldingBrake","SMBS_CNCBrake"):
    assert not commands[name].IsActive(), name
assert ("SMBS_FastSearch" in commands) == wb.is_fast_search_enabled()
assert commands["SMBS_DxfManual"].IsActive()
assert "freecad.bendseq.commands.pressbrake_2d" not in sys.modules
assert commands["SMBS_ToolingPriorities"].GetResources()["MenuText"]
assert not commands["SMBS_ToolingPriorities"].IsActive()
assert set(commands) == set(wb.COMMANDS_MAP) - (set() if wb.is_fast_search_enabled() else {"SMBS_FastSearch"})
assert len(commands) == 21 + int(wb.is_fast_search_enabled()), commands.keys()
assert commands["SMBS_About"].IsActive()
assert commands["SMBS_MachineProfiles"].GetResources()["MenuText"]
assert "freecad.bendseq.commands.machine_profile_catalog" not in sys.modules
assert "freecad.bendseq.ui.about" not in sys.modules
assert commands["SMBS_FoldingBrake"].GetResources()["MenuText"]
assert "freecad.bendseq.folding_brake.command" not in sys.modules
assert "freecad.bendseq.folding_brake.geometry" not in sys.modules
assert "SMBS_MeshCheck" in commands and "SMBS_BendInstructionsPdf" in commands
assert not any(n.startswith(("freecad_smbs", "smbs_core")) for n in sys.modules)
'''
        subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT, check=True)

    def test_release_archive_contains_only_runtime_tooling_and_no_dev_files(self):
        import io
        import shutil
        from zipfile import ZipFile

        if shutil.which("git") is None or not (ROOT / ".git").exists():
            self.skipTest("requires a Git checkout")
        archive = subprocess.check_output(
            ["git", "archive", "--worktree-attributes", "--format=zip", "HEAD"],
            cwd=ROOT,
        )
        with ZipFile(io.BytesIO(archive)) as bundle:
            members = {member for member in bundle.namelist() if not member.endswith("/")}
        self.assertFalse(any(member.startswith(
            ("tests/", "scripts/", "tools/", ".github/", "demo/", "docs/media/")
        ) or member.endswith((".ts", ".gitkeep")) for member in members))
        self.assertTrue({
            "package.xml", "Init.py", "InitGui.py", "LICENSE-Code", "LICENSE-Assets",
            "freecad/bendseq/init_gui.py",
            "freecad/bendseq/resources/translations/BendSeq_ru.qm",
            "freecad/bendseq/resources/panels/MeshPreferences.ui",
        }.issubset(members))
        root = "freecad/bendseq/resources/default_toollibrary/"
        expected = {root + relative for relative in (
            "Backgauge/Backgauge.FCStd", "Clamp/Clamp.FCStd",
            "machine_frame/machine_frame.FCStd",
        )}
        expected.add("freecad/bendseq/folding_brake/models/ManualFoldingBrake.FCStd")
        # Check that Git exports only the maintained CAD assets, never test parts
        # or a local punch/die library.
        self.assertEqual({name for name in members if name.lower().endswith(".fcstd")}, expected)
