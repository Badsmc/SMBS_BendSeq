"""Regression checks for reuse across display and collision screening."""
import unittest
from types import SimpleNamespace

from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d.native_tool_loader import LoadedTool, _clone_loaded_tool


class Shape:
    calls = 0

    def tessellate(self, tolerance):
        self.calls += 1
        return [SimpleNamespace(x=x, y=y, z=0) for x, y in
                ((0, 0), (1, 0), (0, 1))], [(0, 1, 2)]


class MeshReuse(unittest.TestCase):
    def test_clone_reload_and_cancel(self):
        shape = Shape()

        def load():
            return LoadedTool("a", "DIE", "a", shape, shape, 0, 90)

        def prepare(tool, tree=True, check=lambda: None):
            return mesh._prepared_mesh("die", tool, check, tree)

        tool = load()
        triangles, _ = prepare(tool, False)
        clone = _clone_loaded_tool(tool)
        points, tree = prepare(clone)
        self.assertIs(points, triangles)
        self.assertIs(prepare(tool)[1], tree)
        self.assertEqual(shape.calls, 1)

        def cancel():
            raise mesh.MeshBudgetExpired()

        with self.assertRaises(mesh.MeshBudgetExpired):
            prepare(tool, check=cancel)
        self.assertIsNot(prepare(load())[1], tree)
        self.assertEqual(shape.calls, 2)
