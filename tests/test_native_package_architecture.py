"""Native namespace, headless isolation and registration contracts."""
import ast
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NativeArchitectureTest(unittest.TestCase):
    def test_tool_assignment_edit_path_avoids_full_cycle_rebuild(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        handler = methods["_on_operation_tool_assignment_changed"]
        calls = {
            node.func.attr for node in ast.walk(handler)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertNotIn("_ensure_press_cycle_controller", calls)
        self.assertNotIn("draw", calls)
        self.assertNotIn("_update_operation_tooling_columns", calls)
        self.assertIn("setText", calls)

        columns = methods["_update_operation_tooling_columns"]
        column_source = ast.get_source_segment(source, columns)
        self.assertIn("book.reconcile(all_operations)", column_source)
        self.assertIn("for index, operation in indexed_operations", column_source)

        controller = methods["_ensure_press_cycle_controller"]
        controller_source = ast.get_source_segment(source, controller)
        self.assertIn("use_cache=True", controller_source)
        self.assertIn("_operation_cross_sections_cache", controller_source)

    def test_mesh_uses_one_orientation_snapshot_for_both_tooling_paths(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        method = methods["_run_mesh_sequence_check"]
        body = ast.get_source_segment(source, method)
        self.assertIn("orientation_map = dict(self._effective_operation_orientation_map())", body)
        self.assertIn("cycle.loading_orientation_by_bend = orientation_map", body)
        self.assertIn("assigned_profiles, orientation_map", body)
        self.assertIn('"MESH_ORIENTATION_SNAPSHOT"', body)
        self.assertIn("reverse_axis_for_operation(", body)

    def test_operation_selection_does_not_rebuild_tooling_cycle(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        handler = methods["_on_operation_selected"]
        calls = {
            node.func.attr for node in ast.walk(handler)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertNotIn("_ensure_press_cycle_controller", calls)
        self.assertIn("_draw_flat_pattern", calls)
        self.assertNotIn("_update_operations_visual_state", calls)
        self.assertIn("OPERATION_SELECTION_DEFERRED_CYCLE_REBUILD", ast.get_source_segment(source, handler))

    def test_per_operation_mesh_reuses_live_simulation_cycle(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        mesh_source = (ROOT / "freecad/bendseq/core/kinematics2d/operation_tool_mesh_screen.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        body = ast.get_source_segment(source, methods["_run_mesh_sequence_check"])
        self.assertIn("preview_cycle=cycle", body)
        self.assertIn("if preview_cycle is None:", mesh_source)
        self.assertIn("cycle = preview_cycle", mesh_source)
        self.assertIn("cycle.loading_orientation_by_bend = dict(orientations or {})", mesh_source)
        self.assertIn("screen_mesh_sequence(", mesh_source)

    def test_manual_bend_selection_is_draft_only_until_ok(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        click = methods["_select_flat_bend"]
        calls = {
            node.func.attr for node in ast.walk(click)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertNotIn("_apply_manual_order", calls)
        self.assertIn("_draw_flat_pattern", calls)
        self.assertIn("_sync_manual_order_input", calls)
        self.assertIn("MANUAL_FLAT_BEND_DRAFTED", ast.get_source_segment(source, click))

        commit = methods["_commit_manual_sequence"]
        commit_calls = {
            node.func.attr for node in ast.walk(commit)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertIn("set_bend_order", commit_calls)
        self.assertIn("_reorder_operation_rows_lightweight", commit_calls)
        self.assertIn("_refresh_flat_sequence_overlay", commit_calls)
        self.assertNotIn("_populate_operations", commit_calls)
        self.assertNotIn("_ensure_press_cycle_controller", commit_calls)
        self.assertNotIn("_update_tooling_status_label", commit_calls)
        self.assertNotIn("draw", commit_calls)
        self.assertNotIn("_fast_apply_skip_table_gauge", ast.get_source_segment(source, commit))

    def test_manual_order_ok_commits_and_cancel_discards_local_draft(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        finish = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "finish_sequence"
        )
        body = ast.get_source_segment(source, finish)
        self.assertIn("self._commit_manual_sequence()", body)
        self.assertIn("self._manual_sequence_prefix = list(self._prefix_before_edit)", body)
        self.assertNotIn("self._apply_manual_order(self._sequence_before_edit)", body)

        toggle = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "toggle_sequence"
        )
        toggle_body = ast.get_source_segment(source, toggle)
        self.assertIn("self._prefix_before_edit = list(self._manual_sequence_prefix)", toggle_body)
        self.assertIn("self._manual_sequence_prefix = []", toggle_body)
        self.assertIn("self.manual_order_input.clear()", toggle_body)
        self.assertLess(
            toggle_body.index("self._prefix_before_edit ="),
            toggle_body.index("self._manual_sequence_prefix = []"),
        )

    def test_mesh_checks_all_operations_not_only_manual_prefix(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        mesh = ast.get_source_segment(source, methods["_run_mesh_sequence_check"])
        self.assertIn("operations = self.session.controller.operation_steps", mesh)
        self.assertNotIn("operations = operations[:len(prefix)]", mesh)

    def test_auto_tooling_does_not_run_mesh_automatically(self):
        source = (ROOT / "freecad/bendseq/ui/auto_tool_selection_task.py").read_text(encoding="utf-8")
        self.assertNotIn("workspace._run_mesh_sequence_check(", source)
        self.assertIn("TOOLING_PLAN_APPLIED_MESH_PENDING", source)
        self.assertIn("workspace._manual_order_requires_tooling_review = False", source)

    def test_mesh_waits_for_manual_order_commit_and_tooling_review(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        mesh = ast.get_source_segment(source, methods["_run_mesh_sequence_check"])
        self.assertIn("self._manual_selection_enabled", mesh)
        self.assertIn("self._manual_order_requires_tooling_review", mesh)
        auto = ast.get_source_segment(source, methods["_run_manual_order_tooling_review"])
        self.assertIn("self._manual_selection_enabled", auto)
        self.assertNotIn("_apply_typed_manual_order", auto)

    def test_disabled_fast_actions_are_removed_from_existing_freecad_menu(self):
        source = (ROOT / "freecad/bendseq/workbench.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        cleanup = ast.get_source_segment(source, methods["_remove_disabled_fast_actions"])
        self.assertIn("menu.removeAction(action)", cleanup)
        self.assertIn("toolbar.removeAction(action)", cleanup)
        self.assertIn("for menu in main_window.findChildren(QtWidgets.QMenu)", cleanup)
        self.assertIn("if fast_search_enabled()", cleanup)

        activated = methods["Activated"]
        activated_source = ast.get_source_segment(source, activated)
        self.assertIn("_remove_disabled_fast_actions()", activated_source)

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


    def test_manual_order_controls_are_available_in_collapsed_section(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        self.assertNotIn("order_card.hide()", source)
        self.assertNotIn("self.manual_order_input.hide()", source)
        self.assertIn("order_content.hide()", source)
        self.assertIn("order_toggle.toggled.connect(set_order_expanded)", source)
        self.assertIn("self.manual_order_input.returnPressed.connect(self._apply_typed_manual_order)", source)
        self.assertIn("order_body.insertWidget(4, self.manual_validate_3d_btn)", source)

    def test_incomplete_operation_tooling_keeps_workpiece_preview_visible(self):
        source = (ROOT / "freecad/bendseq/commands/pressbrake_2d.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        preview = ast.get_source_segment(source, methods["_update_3d_preview"])
        self.assertIn("incomplete_operation_tooling = (", preview)
        self.assertIn("len(operation_book) > 0", preview)
        self.assertIn('"COIN3D_SHEET_ONLY_PREVIEW"', preview)
        self.assertIn("except Exception as exc:", preview)
        self.assertIn("replace(self.tooling_setup, visible=False)", preview)
        self.assertNotIn(
            'raise PreviewMeshError(\n                                "Per-operation tooling is incomplete',
            preview,
        )
        self.assertLess(preview.index("viewer.set_sheet_faces"), preview.index("viewer.update_tools"))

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

    def test_workbench_defers_command_imports_until_registration(self):
        source = (ROOT / "freecad/bendseq/workbench.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_level_imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        imported = []
        for node in top_level_imports:
            imported.extend([alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""])
        self.assertFalse(any(name.startswith(("freecad.bendseq.commands", "freecad.bendseq.integration", "freecad.bendseq.core.kinematics2d")) for name in imported))
        register = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "register_commands")
        self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "import_module" for node in ast.walk(register)))
        self.assertIn("COMMANDS_MAP[name] = command_class", ast.get_source_segment(source, register))

    def test_gui_entrypoints_register_once_and_keep_command_ids(self):
        code = '''
import importlib, sys, types
from unittest.mock import patch
import freecad.bendseq
import freecad.bendseq.ui.mesh_preferences as mesh
seen = []
commands = {}
gui = types.ModuleType("FreeCADGui")
gui.Workbench = object
gui.listWorkbenches = lambda: {"SMBSWorkbench": True} if seen else {}
gui.addWorkbench = lambda bench: seen.append(type(bench).__name__)
gui.addIconPath = lambda path: None
gui.addLanguagePath = lambda path: None
gui.updateLocale = lambda: None
gui.addPreferencePage = lambda *args: None
gui.listCommands = lambda: list(commands)
gui.addCommand = lambda key, cmd: commands.setdefault(key, cmd)
sys.modules["FreeCADGui"] = gui
warnings = []
app = types.ModuleType("FreeCAD")
app.Console = types.SimpleNamespace(PrintWarning=warnings.append)
class FakeParams:
    def GetContents(self): return []
    def GetBool(self, key, default=False): return default
    def GetString(self, key, default=""): return default
    def GetInt(self, key, default=0): return default
    def GetFloat(self, key, default=0.0): return default
    def SetBool(self, key, value): pass
    def SetString(self, key, value): pass
    def SetInt(self, key, value): pass
    def SetFloat(self, key, value): pass
app.ParamGet = lambda path: FakeParams()
sys.modules["FreeCAD"] = app
with patch.object(freecad.bendseq, "enabled", return_value=True), patch.object(mesh, "migrate_mesh_preferences"):
    exec(open("InitGui.py").read(), {})
    modern = importlib.import_module("freecad.bendseq.init_gui")
    importlib.reload(modern)
assert seen == ["SMBSWorkbench"], seen
wb = modern.workbench
with patch.object(wb, "fast_search_enabled", return_value=False), patch("freecad.bendseq.ui.qt_compat.qt_modules", return_value=(None, None, None)), patch("freecad.bendseq.core.kinematics2d.developer_debug_log.set_debug_log_enabled"):
    wb.register_commands()
    wb.register_commands()
assert "SMBS_FastSearch" not in commands, commands.keys()
assert "SMBS_BendInstructionsPdf" in commands, (commands.keys(), warnings)
manual = wb.SMBSWorkbench()
menus, toolbars = [], []
manual.appendMenu = lambda menu_path, items: menus.append((menu_path, list(items)))
manual.appendToolbar = lambda title, items: toolbars.append((title, list(items)))
with patch.object(wb, "fast_search_enabled", return_value=False), patch.object(wb, "register_commands"):
    manual.Initialize()
assert "SMBS_FastSearch" not in [item for _path, items in menus for item in items]
assert "SMBS_FastSearch" not in toolbars[-1][1]
menu_items = {item for _path, items in menus for item in items}
required = {
    "SMBS_LoadPart", "SMBS_DxfManual", "SMBS_ToolingTab", "SMBS_Tooling",
    "SMBS_Backgauge", "SMBS_ToolLayout", "SMBS_Manual", "SMBS_SequenceCatalog",
    "SMBS_PressBrake2D", "SMBS_MeshCheck", "SMBS_BendInformation",
    "SMBS_BendInstructionsPdf", "SMBS_Settings",
}
assert required <= menu_items, required - menu_items
# Settings is available even when no part is loaded.
from freecad.bendseq.commands.pressbrake_2d import SettingsCommand
with patch("freecad.bendseq.commands.pressbrake_2d._has_loaded_part", return_value=False):
    assert SettingsCommand().IsActive()
# Enabling the feature registers the command and exposes it in both surfaces.
with patch.object(wb, "fast_search_enabled", return_value=True):
    with patch("freecad.bendseq.ui.qt_compat.qt_modules", return_value=(None, None, None)), patch("freecad.bendseq.core.kinematics2d.developer_debug_log.set_debug_log_enabled"):
        wb.register_commands()
    with patch.object(wb, "register_commands"):
        manual.Initialize()
assert "SMBS_FastSearch" in commands
assert "SMBS_FastSearch" in [item for _path, items in menus for item in items]
assert "SMBS_FastSearch" in toolbars[-1][1]
assert not any(n.startswith(("freecad_smbs", "smbs_core")) for n in sys.modules)
'''
        subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT, check=True)
