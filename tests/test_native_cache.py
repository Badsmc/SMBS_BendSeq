"""Native tool cache regressions without an active CAD document."""
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import native_tool_loader as loader


class NativeCache(TestCase):
    def setUp(self):
        loader.clear_native_tool_cache()
        self.addCleanup(loader.clear_native_tool_cache)
        self.tool = loader.LoadedTool("a", "DIE", "a", object(), object(), 0, 90)

    def test_profile_changes_and_legacy_fallback(self):
        with TemporaryDirectory() as root, patch.object(loader, "HAS_FREECAD", True):
            library = loader.ToolLibrary25D(root)
            kind = loader.ToolKind.DIE
            profile = library.profile_path("D1", kind)
            profile.parent.mkdir(exist_ok=True, parents=True)
            cad = profile.parent / "D1.FCStd"
            cad.touch()
            profile.write_bytes(b'{"v_opening_mm":12}')
            stamp = profile.stat().st_mtime_ns
            with patch.object(loader, "_cached_tool", return_value=self.tool) as lookup:
                def key():
                    loader.load_native_die(cad, root)
                    return lookup.call_args.args[0]

                first = key()
                self.assertEqual(first, key())
                profile.write_bytes(b'{"v_opening_mm":20}')
                os.utime(profile, ns=(stamp, stamp))
                second = key()
                self.assertNotEqual(first, second)
                profile.unlink()
                self.assertNotEqual(second, key())

    def test_cached_punch_moves_only_the_private_copy(self):
        from types import SimpleNamespace
        copies = []

        class Shape:
            def __init__(self, z):
                self.z = z

            def copy(self):
                copies.append(self.z)
                return Shape(self.z)

            def translate(self, vector):
                self.z += vector[2]

        with TemporaryDirectory() as root, patch.object(loader, "HAS_FREECAD", True), \
                patch.object(loader, "App", SimpleNamespace(Vector=lambda *xyz: xyz), create=True), \
                patch.object(loader, "_tool_key", return_value="p"):
            from pathlib import Path
            path = Path(root) / "p.FCStd"
            path.touch()
            shape = Shape(12)
            punch = loader.LoadedTool("p", "PUNCH", str(path), object(), shape, 0, 90,
                                      ram_z_mm=12, validity_proof=(shape, (True, "")))
            loader._remember_tool("p", punch)
            copies.clear()
            tools = [loader.load_native_punch(path, z, root) for z in (12, -3, 0, 12)]
            self.assertEqual(copies, [12] * 4)
            self.assertEqual([t.machine_shape.z for t in tools], [12, -3, 0, 12])
            for t in tools:
                self.assertIs(t.validity_proof[0], t.machine_shape)
                self.assertIs(t.mesh_generation, punch.mesh_generation)
            self.assertEqual(loader._NATIVE_TOOLS["p"].machine_shape.z, 12)
            with self.assertRaises(ValueError):
                loader.load_native_punch(path, float("nan"), root)

    def test_lru_clone_and_clear(self):
        n = loader._MAX_NATIVE_TOOLS
        for i in range(n):
            loader._remember_tool(i, self.tool)
        active = loader._cached_tool(0)
        self.assertIsNot(active, self.tool)
        loader._remember_tool(n, self.tool)
        self.assertIsNone(loader._cached_tool(1))
        self.assertIsNotNone(loader._cached_tool(0))
        for i in range(n+1, 1000):
            loader._remember_tool(i, self.tool)
        self.assertEqual(len(loader._NATIVE_TOOLS), n)
        loader.clear_native_tool_cache()
        self.assertFalse(loader._NATIVE_TOOLS)
        self.assertIs(active.mesh_generation, self.tool.mesh_generation)

    def test_upcoming_lengths_keep_mounts_distinct_and_lru_ties(self):
        from dataclasses import replace
        for i in range(12):
            loader._remember_tool(i, replace(self.tool, kind="PUNCH", is_virtual_length=True,
                                             length_mm=195 if i < 2 else 100+i,
                                             punch_reversed=i == 1))
        before = loader.native_cache_stats()
        loader.prioritize_native_lengths([195, 102, 195])
        self.assertEqual(loader.native_cache_stats(), before)
        loader._remember_tool(12, self.tool)
        self.assertIsNone(loader._cached_tool(3))
        self.assertIsNotNone(loader._cached_tool(2))
        self.assertFalse(loader._cached_tool(0).punch_reversed)
        self.assertTrue(loader._cached_tool(1).punch_reversed)
