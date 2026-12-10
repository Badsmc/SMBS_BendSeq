import ast
from pathlib import Path
import unittest


class SimulationPlaybackPerformanceTest(unittest.TestCase):
    def test_playback_machine_update_skips_clamps_and_can_skip_gauge_rebuild(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/ui/coin3d_viewer.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "update_machine"
        )
        source_text = ast.unparse(method)
        self.assertIn("if playback", source_text)
        self.assertIn("if update_gauges", source_text)
        playback_source = source_text.split("if playback:", 1)[1].split("else:", 1)[0]
        # Clamps may be initialized once if playback starts before any normal
        # draw; an already initialized layout is never rebuilt per frame.
        self.assertIn("self._machine.clamp_config_key is None", playback_source)
        self.assertIn("self._machine.update_clamps", playback_source)

    def test_playback_keeps_static_frame_and_cached_clamps_visible(self):
        machine = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/ui/coin3d_machine.py"
        )
        viewer = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/ui/coin3d_viewer.py"
        )
        machine_tree = ast.parse(machine.read_text(encoding="utf-8"))
        frame = next(
            node for node in ast.walk(machine_tree)
            if isinstance(node, ast.FunctionDef) and node.name == "update_frame"
        )
        frame_source = ast.unparse(frame)
        self.assertIn("visible and (not self.frame_error)", frame_source)
        viewer_tree = ast.parse(viewer.read_text(encoding="utf-8"))
        update = next(
            node for node in ast.walk(viewer_tree)
            if isinstance(node, ast.FunctionDef) and node.name == "update_machine"
        )
        update_source = ast.unparse(update)
        self.assertIn("self._machine.clamp_config_key is None", update_source)
        self.assertIn("self._machine.update_clamps", update_source)
        self.assertNotIn("self._machine.clamps.whichChild.setValue", update_source)

    def test_static_machine_and_clamp_meshes_enable_coin_render_caching(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/ui/coin3d_machine.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        helper = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_enable_static_cache"
        )
        helper_source = ast.unparse(helper)
        self.assertIn("renderCaching", helper_source)
        self.assertIn("boundingBoxCaching", helper_source)
        mesh = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_mesh_node"
        )
        self.assertIn("_enable_static_cache", ast.unparse(mesh))
        clamps = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_virtual_clamps"
        )
        self.assertIn("_enable_static_cache", ast.unparse(clamps))

    def test_playback_machine_frame_avoids_rechecking_static_machine_files(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/ui/coin3d_machine.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "update_frame"
        )
        source_text = ast.unparse(method)
        self.assertLess(source_text.index("if playback"), source_text.index("_frame_file_key"))

    def test_playback_skips_expensive_diagnostic_sampling_without_recording(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/commands/pressbrake_2d.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_trace_drawn_frame"
        )
        source_text = ast.unparse(method)
        self.assertIn("self.timer.isActive()", source_text)
        self.assertIn("not tracing", source_text)
        self.assertIn("compute_machine_cutting_plane_section", source_text)

    def test_animation_draw_skips_nonvisual_task_panel_refreshes(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/commands/pressbrake_2d.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        draw = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "draw"
        )
        playback_branch = next(
            node for node in draw.body
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "playback"
        )
        branch_source = ast.unparse(playback_branch)
        self.assertIn("return self._update_3d_preview()", branch_source)
        self.assertNotIn("_refresh_flange_warning", branch_source)
        self.assertNotIn("_update_task_progress", branch_source)
        self.assertNotIn("_update_loading_orientation_label", branch_source)

    def test_selected_auto_variant_defers_forced_3d_preview_refresh(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/ui/auto_tool_selection_task.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        refresh = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "refresh_active_variant_preview"
        )
        refresh_source = ast.unparse(refresh)
        self.assertIn("_ensure_press_cycle_controller", refresh_source)
        self.assertIn("_configure_for_active_bend", refresh_source)
        self.assertIn("_update_3d_preview(force=True)", refresh_source)
        apply_result = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "apply_review_result"
        )
        apply_source = ast.unparse(apply_result)
        self.assertIn("QTimer.singleShot(0, refresh_active_variant_preview)", apply_source)
        self.assertNotIn("workspace.draw()", apply_source)

    def test_backgauge_geometry_cache_is_checked_before_geometry_load(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "freecad/bendseq/commands/pressbrake_2d.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_backgauge_preview_position"
        )
        source_text = ast.unparse(method)
        self.assertLess(
            source_text.index("if key in self._backgauge_preview_cache"),
            source_text.index("self._gauge_limit_geometry(index)"),
        )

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
