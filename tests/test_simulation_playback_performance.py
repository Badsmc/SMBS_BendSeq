import ast
from pathlib import Path
import unittest


class SimulationPlaybackPerformanceTest(unittest.TestCase):
    def test_same_operation_playback_tick_does_not_refresh_the_full_operation_table(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/commands/pressbrake_2d.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        advance = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "advance"
            and any(
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "_configure_for_active_bend"
                for call in ast.walk(node)
            )
        )
        assignment = next(
            node for node in ast.walk(advance)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "angle_only"
                    for target in node.targets)
        )
        condition = ast.unparse(assignment.value)
        self.assertIn("active_bend_index == previous_bend", condition)
        self.assertIn("PlaybackStatus.PLAYING", condition)
        self.assertNotIn("dxf_manual", condition)

        configure = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_configure_for_active_bend"
        )
        source_text = ast.unparse(configure)
        self.assertIn("if angle_only:", source_text)
        self.assertIn("self._update_operations_visual_state()", source_text)


if __name__ == "__main__":
    unittest.main()
