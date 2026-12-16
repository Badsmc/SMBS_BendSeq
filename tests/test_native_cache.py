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
