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


class PanelReuse(unittest.TestCase):
    def test_selection_scope_and_invalidation(self):
        from unittest.mock import patch

        build = SimpleNamespace(panels=[SimpleNamespace(panel_id="A")],
                                panel_faces=[object()])
        session = SimpleNamespace(panel_build=build)
        zone = SimpleNamespace(thickness_mm=2)
        state = SimpleNamespace(ordered_bends=[SimpleNamespace(bend_zone=zone)],
                                graph=SimpleNamespace(panels=["A"]))
        cache = mesh.PanelGeometry()

        def prepare():
            return cache.prepare(session, state, lambda: None)

        def build_mesh(*args):
            yield None
            return {"A": ()}

        with patch.object(mesh, "_panel_meshes", side_effect=build_mesh) as make:
            first = prepare()
            self.assertIs(first, prepare())
            self.assertEqual(make.call_count, 1)
            zone.thickness_mm = 3
            second = prepare()
            self.assertIsNot(first[1], second[1])
            build.panel_faces[0] = object()
            make.side_effect = mesh.MeshBudgetExpired
            with self.assertRaises(mesh.MeshBudgetExpired):
                prepare()
            make.side_effect = build_mesh
            self.assertIsNot(second, prepare())
            self.assertEqual(make.call_count, 4)
            mesh.PanelGeometry().prepare(session, state, lambda: None)
            self.assertEqual(make.call_count, 5)

