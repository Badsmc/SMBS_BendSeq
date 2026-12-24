"""Headless contracts for the independently replaceable BendSeq SVGs."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET
import sys
import unittest

from freecad.bendseq import icon_theme as theme

ROOT = Path(__file__).resolve().parents[1]
if ROOT.name == ".github":
    ROOT = ROOT.parent
PACKAGE = ROOT / "freecad" / "bendseq"
SVG = "{http://www.w3.org/2000/svg}"


class TestMinimal24Icons(unittest.TestCase):
    def test_assets_and_transparent_background(self):
        light = theme._MINIMAL / "light"
        dark = theme._MINIMAL / "dark"
        names = {p.name for p in light.glob("*.svg")}
        # Required runtime icons are checked against source references below.
        self.assertTrue(names)
        self.assertEqual(names, {p.name for p in dark.glob("*.svg")})
        disabled = theme._MINIMAL / "disabled"
        self.assertEqual(names, {p.name for p in disabled.glob("*.svg")})
        for folder in (light, dark, disabled):
            for name in names:
                with self.subTest(theme=folder.name, icon=name):
                    elt = ET.parse(folder / name).getroot()
                    self.assertEqual(elt.tag, SVG + "svg")
                    self.assertEqual(elt.get("viewBox"), "0 0 64 64")
                    self.assertEqual((elt.get("width"), elt.get("height")), ("24", "24"))
                    self.assertTrue(elt.findall(".//"+SVG+"g"))
                    colors = set()
                    for shape in elt.iter():
                        self.assertIn(shape.tag[len(SVG):], {"svg","title","g","path","rect","ellipse"})
                        if shape.tag == SVG+"path":
                            self.assertTrue(shape.get("d"))
                        if shape.tag == SVG+"rect":
                            self.assertLess(float(shape.get("width")), 64)
                        for attr in ("stroke", "fill"):
                            value = shape.get(attr)
                            if value and value not in ("none", "white"):
                                self.assertRegex(value, "^#[0-9A-Fa-f]{6}$")
                                colors.add(value)
                    self.assertTrue(colors)
                    colored = any(len({v[1:3],v[3:5],v[5:7]}) > 1 for v in colors)
                    self.assertEqual(colored, folder != disabled)
        # Keep the approved light silhouette in the disabled mode.
        for name in names:
            def geometry(folder):
                root = ET.parse(folder / name).getroot()
                return [(e.tag, e.get("fill") == "none", e.get("stroke") == "none",
                         {k:v for k,v in e.attrib.items() if k not in ("fill","stroke")})
                        for e in root.iter()]
            self.assertEqual(geometry(light), geometry(disabled), name)
        for name in ("gui_workbench.svg", "preferences-bendseq.svg"):
            self.assertEqual(ET.parse(theme._ORIGINAL / name).getroot().tag, SVG+"svg")

    def test_preferences_uses_workbench_logo(self):
        self.assertEqual((theme._ORIGINAL / "preferences-bendseq.svg").read_bytes(),
                         (theme._ORIGINAL / "gui_workbench.svg").read_bytes())

    def test_theme_resolution_and_original_fallback(self):
        for dark in (False, True):
            with patch.object(theme, "is_dark_theme", return_value=dark):
                name = "btn_fast.svg"
                self.assertEqual(theme.icon_path(name),
                    theme._MINIMAL / ("dark" if dark else "light") / name)
                self.assertEqual(theme.icon_path("gui_workbench.svg"),
                                 theme._ORIGINAL / "gui_workbench.svg")
        self.assertEqual(theme.icon_path("not-provided.svg"),
                         theme._ORIGINAL / "not-provided.svg")

    def test_all_referenced_independent_icons_have_both_variants(self):
        names = set()
        for file in PACKAGE.rglob("*.py"):
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    value = node.value
                    if value.startswith("btn_") and value.endswith(".svg"):
                        names.add(value)
        self.assertGreaterEqual(len(names), 80)
        for name in names:
            for appearance in ("light","dark"):
                self.assertTrue((theme._MINIMAL / appearance / name).is_file(), name)
        for prefix in ("fast", "mesh"):
            for state in ("running", "done", "warning", "error"):
                for appearance in ("light", "dark"):
                    self.assertTrue((theme._MINIMAL / appearance /
                                    f"status_{prefix}_{state}.svg").is_file())
        self.assertTrue({"btn_fast.svg", "btn_simulation.svg",
                         "btn_bend_plan_pdf.svg", "btn_mesh.svg"}.issubset(names))

    def test_native_commands_keep_their_own_icons_and_availability(self):
        from freecad.bendseq import workbench as wb
        actions = {name: Mock() for name in (wb.CMD_AUTO_TOOLING, "SMBS_ToolLayout", wb.CMD_PROGRAM)}
        host = SimpleNamespace(Command=SimpleNamespace(
            get=lambda name: SimpleNamespace(getAction=lambda: [actions[name]])))
        with patch.object(wb, "FreeCADGui", host), patch.object(wb, "_REGISTERED_COMMANDS", set(actions)), \
                patch.object(theme, "action_icon", side_effect=lambda name: name):
            wb._sync_command_icons()
        actions[wb.CMD_AUTO_TOOLING].setIcon.assert_called_once_with("btn_tool_layout.svg")
        actions["SMBS_ToolLayout"].setIcon.assert_called_once_with("btn_station_layout.svg")
        actions[wb.CMD_PROGRAM].setIcon.assert_called_once_with("btn_program.svg")
        for action in actions.values():
            action.setEnabled.assert_not_called()
            action.triggered.connect.assert_not_called()

    def test_binding_does_not_change_action_handlers(self):
        button = Mock()
        factory = Mock(Off=0, On=1, Disabled=2)
        qt = SimpleNamespace(QtCore=SimpleNamespace(Qt=SimpleNamespace(ToolButtonIconOnly=7),
                                                    QSize=lambda: ()),
                             QtGui=SimpleNamespace(QIcon=factory))
        with patch.dict(sys.modules, {"PySide": qt}), patch.object(theme, "is_dark_theme", return_value=False):
            self.assertIs(theme.set_action_icon(button, "btn_play.svg", compact=True), button)
        factory.assert_called_once_with(str(theme._MINIMAL / "light" / "btn_play.svg"))
        button.setIcon.assert_called_once_with(factory.return_value)
        disabled = str(theme._MINIMAL / "disabled" / "btn_play.svg")
        self.assertEqual([c.args for c in factory.return_value.addFile.call_args_list],
                         [(disabled, (), 2, 0), (disabled, (), 2, 1)])
        button.setToolButtonStyle.assert_called_once_with(7)
        button.setText.assert_not_called()
        button.setEnabled.assert_not_called()
        button.clicked.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
