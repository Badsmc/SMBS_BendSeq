"""Addon Manager submission-review safeguards."""
from pathlib import Path
import ast
import unittest
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
NS = {"pkg": "https://wiki.freecad.org/Package_Metadata"}


class AddonReviewPreflightTest(unittest.TestCase):
    def test_public_maintainer_contact(self):
        manifest = ET.parse(ROOT / "package.xml").getroot()
        maintainer = manifest.find("pkg:maintainer", namespaces=NS)
        self.assertIsNotNone(maintainer)
        self.assertEqual(maintainer.get("email"), "aleksejev.vi@gmail.com")

    def test_optional_media_and_demo_parts_are_not_bundled(self):
        self.assertFalse((ROOT / "docs" / "media").exists())
        self.assertFalse((ROOT / "demo").exists())

    def test_entrypoint_imports_are_deferred(self):
        # Both GUI entrypoints import only a small workbench registration
        # module, never the simulator or its geometry engine.
        for path in ("InitGui.py", "freecad/bendseq/init_gui.py"):
            code = (ROOT / path).read_text(encoding="utf-8")
            self.assertNotIn("commands.pressbrake_2d", code)
            self.assertNotIn("integration.dxf_manual", code)
        tree = ast.parse((ROOT / "freecad/bendseq/workbench.py").read_text(
            encoding="utf-8"
        ))
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                self.assertNotIn(
                    node.module,
                    ("freecad.bendseq.commands.pressbrake_2d",
                     "freecad.bendseq.integration.dxf_manual"),
                )


if __name__ == "__main__":
    unittest.main()
