from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.fast_bend_templates import default_template_path


class FastTemplatePathTest(unittest.TestCase):
    def test_default_path_is_under_freecad_user_templates(self):
        with TemporaryDirectory() as tmp:
            expected = Path(tmp) / "FreeCAD" / "BendSeq" / "templates"
            with patch("freecad.bendseq.paths.user_templates", return_value=expected):
                with patch.object(Path, "home", return_value=Path(tmp) / "home"):
                    self.assertEqual(default_template_path(), expected / "bend_templates.v1.json")

    def test_legacy_home_template_is_copied_without_removing_or_overwriting(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            legacy = home / ".smbs" / "bend_templates.v1.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text('{"legacy":true}', encoding="utf-8")
            target_root = Path(tmp) / "FreeCAD" / "BendSeq" / "templates"
            with patch("freecad.bendseq.paths.user_templates", return_value=target_root):
                with patch.object(Path, "home", return_value=home):
                    target = default_template_path()
            self.assertEqual(target.read_text(encoding="utf-8"), '{"legacy":true}')
            self.assertTrue(legacy.is_file())

            target.write_text('{"new":true}', encoding="utf-8")
            with patch("freecad.bendseq.paths.user_templates", return_value=target_root):
                with patch.object(Path, "home", return_value=home):
                    default_template_path()
            self.assertEqual(target.read_text(encoding="utf-8"), '{"new":true}')


if __name__ == "__main__":
    unittest.main()
