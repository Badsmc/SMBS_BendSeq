from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
import sys
import unittest
from unittest.mock import patch

from freecad.bendseq.integration.parametric_tool_native import ensure_demo_tool_library


class DemoToolLibraryTest(unittest.TestCase):
    def setUp(self):
        self.freecad = ModuleType("FreeCAD")
        self.part = ModuleType("Part")

    def test_first_initialization_creates_original_demo_set_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def create(recipe, library_root):
                target = Path(library_root) / recipe.kind / (recipe.tool_id + ".FCStd")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"synthetic test file")
                return target

            with patch.dict(sys.modules, {"FreeCAD": self.freecad, "Part": self.part}):
                with patch("freecad.bendseq.integration.parametric_tool_native.create_tool",
                           side_effect=create) as generator:
                    state = ensure_demo_tool_library(root)
                    self.assertEqual(state["status"], "created")
                    self.assertEqual(len(state["created"]), 7)
                    self.assertTrue((root / "demo-library-v1.json").is_file())
                    second = ensure_demo_tool_library(root)
                    self.assertEqual(second, state)
                    self.assertEqual(generator.call_count, 7)

    def test_existing_user_tools_are_never_overwritten_or_mixed_with_demos(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root / "punch" / "operator_tool.FCStd"
            custom.parent.mkdir(parents=True)
            custom.write_bytes(b"user tool")

            with patch.dict(sys.modules, {"FreeCAD": self.freecad, "Part": self.part}):
                with patch("freecad.bendseq.integration.parametric_tool_native.create_tool") as generator:
                    state = ensure_demo_tool_library(root)
            self.assertEqual(state["status"], "existing_user_library")
            self.assertEqual(custom.read_bytes(), b"user tool")
            generator.assert_not_called()

    def test_native_runtime_missing_returns_nonfatal_status(self):
        with TemporaryDirectory() as tmp:
            with patch.dict(sys.modules, {"FreeCAD": None, "Part": None}):
                state = ensure_demo_tool_library(tmp)
            self.assertEqual(state["status"], "unavailable")
            self.assertIn("FreeCAD Part is unavailable", state["reason"])


if __name__ == "__main__":
    unittest.main()
