"""The retained native role resolver needs no obsolete geometry backend."""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from freecad.bendseq.core.geometry_backend.backends.fcstd_loader import (
    RoleResolutionError, RoleResolutionSource, resolve_role,
)
from freecad.bendseq.core.models.tooling import ToolingKind


class RuntimeCleanup(unittest.TestCase):
    def test_native_roles_preserve_sidecar_and_error_contract(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "not_present.FCStd"
            kind, provenance, _ = resolve_role(source, {"kind": "die"})
            self.assertIs(kind, ToolingKind.DIE)
            self.assertIs(provenance, RoleResolutionSource.SIDECAR)
            self.assertEqual(resolve_role(source)[:2], (None, None))
            with self.assertRaises(RoleResolutionError):
                resolve_role(source, {"kind": "unrecognized"})

    def test_native_role_precedence_and_no_open_document_leak(self):
        try:
            import FreeCAD as App
            import Part
        except ImportError as exc:
            self.skipTest(str(exc))
        before = set(App.listDocuments())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "demo.FCStd"
            doc = App.newDocument("RoleMetadataRegression")
            try:
                obj = doc.addObject("Part::Feature", "Die")
                obj.Shape = Part.makeBox(1, 2, 3)
                obj.addProperty("App::PropertyString", "SMBS_Role")
                obj.SMBS_Role = "punch"
                doc.recompute()
                doc.saveAs(str(path))
            finally:
                App.closeDocument(doc.Name)
            result = resolve_role(path, {"kind": "die"})
            self.assertEqual(result[:2], (ToolingKind.PUNCH, RoleResolutionSource.PROPERTY))
        self.assertEqual(set(App.listDocuments()), before)

    def test_replay_and_active_native_trajectory_still_exposed(self):
        from freecad.bendseq.core.kinematics2d.sequence_search_2d import (
            validate_partial_planar_prefix, _classify_step,
        )
        from freecad.bendseq.core.kinematics2d.physical_validation_25d import (
            check_active_25d_bend_trajectory, _source_path,
        )
        from freecad.bendseq.core.kinematics2d.fast_bfm_beam_search import search_fast_candidates
        self.assertTrue(all(callable(f) for f in (
            validate_partial_planar_prefix, _classify_step, check_active_25d_bend_trajectory,
            _source_path, search_fast_candidates,
        )))
        # Retired external PythonOCC import paths must not be required by the
        # active FreeCAD library or any other shipped core module.
        root = Path(__file__).resolve().parents[1] / "freecad" / "bendseq"
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.assertFalse(any(n.name.startswith("OCC.") for n in node.names), str(path))
                elif isinstance(node, ast.ImportFrom):
                    self.assertFalse((node.module or "").startswith("OCC."), str(path))
