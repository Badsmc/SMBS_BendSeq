"""Round trip the native project attachment and per-operation tooling."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import json

from freecad.bendseq.commands.operation_storage import capture, restore
from freecad.bendseq.integration import fcstd_session_store as store
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D, ToolKind, ValidationStatus
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController

try:
    import FreeCAD as App
    import Part
except ImportError:
    App = None


class ProjectPlan(TestCase):
    def setUp(self):
        bends = [NS(bend_id=bid, fixed_panel=i, moving_panel=i+1,
                    axis_xyz=((0, i, 0), (50, i, 0)), angle_deg=90)
                 for i, bid in enumerate(("B01", "B02"))]
        state = FoldState(NS(rooted=lambda _: bends, panels=range(3)), 0)
        ctrl = StagedBendSequenceController(state, order=["B02", "B01"])
        ctrl.add_prebend("B02", 35)
        self.session = NS(controller=ctrl, fold_state=state, canonical_order=ctrl.canonical_order,
                          bend_order=ctrl.order, panel_vertices_xy={"A": [(0,0),(50,0),(0,10)]})
        self.profiles = {}
        for key, kind in (("P", ToolKind.PUNCH), ("D", ToolKind.DIE)):
            self.profiles[key] = NS(tool_id=key, name=key, kind=kind, source_file="",
                validation_status=ValidationStatus.GEOMETRY_VERIFIED, to_dict=lambda k=key: {"id": k})
        pair = ToolingSetup2D(punch=self.profiles["P"], die=self.profiles["D"],
                              match_active_bend_length=True, length_override_mm=37.5)
        self.panel = NS(session=self.session, tooling_setup=ToolingSetup2D(),
            _operation_overrides={"B02.1": pair}, _tool_plan_key=lambda: "key",
            _operation_tools=lambda: {"B02.1": pair, "B02.2": pair, "B01": ToolingSetup2D()},
            _virtual_clamps=lambda: None,
            tool_library=NS(load_tool=lambda key, *a, **kw: self.profiles[key]))

    def test_opposite_mounts_for_one_punch_round_trip_independently(self):
        from dataclasses import replace
        from freecad.bendseq.core.kinematics2d.punch_orientation import oriented_punch
        profile = self.profiles["P"]
        profile.punch_reversed = False
        pair = self.panel._operation_overrides["B02.1"]
        turned = replace(pair, punch=oriented_punch(profile, True))
        self.panel._operation_tools = lambda: {"B02.1": turned, "B02.2": pair}
        rows = json.loads(json.dumps(capture(self.panel)))
        rows["B02.2"].pop("punch_reversed")  # older attachment
        warnings = []
        restore(self.panel, rows, warnings)
        self.assertFalse(warnings)
        self.assertTrue(self.panel._operation_overrides["B02.1"].punch.punch_reversed)
        self.assertFalse(self.panel._auto_plan[1]["B02.2"].punch.punch_reversed)
        self.assertFalse(profile.punch_reversed)

    def test_independent_die_length(self):
        from freecad.bendseq.ui.operation_tooling import operation_setup
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
        from unittest.mock import patch
        setup = operation_setup(self.panel.tooling_setup, self.profiles["P"], self.profiles["D"],
                                195, 165, die_length=835)
        self.panel._operation_tools = lambda: {"B02.1": setup}
        warnings = []
        restore(self.panel, capture(self.panel), warnings)
        self.assertFalse(warnings)
        saved = self.panel._operation_overrides["B02.1"]
        self.assertEqual(saved.effective_die_length_mm(195), 835)
        self.assertEqual(saved.effective_punch_length_mm(195), 165)
        with patch("freecad.bendseq.core.kinematics2d.physical_validation_25d._source_path", return_value="x"), \
                patch("freecad.bendseq.core.kinematics2d.native_tool_loader.load_native_die") as die, \
                patch("freecad.bendseq.core.kinematics2d.native_tool_loader.load_native_punch") as punch:
            list(mesh._native_tools(saved, 165))
            self.assertEqual(die.call_args.kwargs["virtual_length_mm"], 835)
            self.assertEqual(punch.call_args.kwargs["virtual_length_mm"], 165)

    def test_assignment_modes_and_lengths(self):
        rows = json.loads(json.dumps(capture(self.panel)))
        warnings = []
        restore(self.panel, rows, warnings)
        self.assertEqual(warnings, [])
        self.assertEqual(set(self.panel._operation_overrides), {"B02.1"})
        self.assertEqual(self.panel._operation_overrides["B02.1"].length_override_mm, 37.5)
        self.assertEqual(self.panel._auto_plan[1]["B02.2"].die.tool_id, "D")
        self.assertIsNone(self.panel._auto_plan[1]["B01"].die)
        self.profiles["P"].to_dict = lambda: {"id": "changed"}
        restore(self.panel, rows, warnings)
        self.assertTrue(warnings)
        locked = self.panel._operation_overrides["B02.1"]
        self.assertIsNone(locked.punch)
        self.assertFalse(locked.visible)
        self.panel._operation_tools = lambda: self.panel._operation_overrides
        self.assertEqual(capture(self.panel)["B02.1"], rows["B02.1"])
        self.profiles["P"].to_dict = lambda: {"id": "P"}
        restore(self.panel, capture(self.panel), [])
        self.assertEqual(self.panel._operation_overrides["B02.1"].punch.tool_id, "P")

    @skipUnless(App, "FreeCAD required")
    def test_native_multiple_passes(self):
        from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
        self.session.controller.add_prebend("B02", 65, append=True)
        self.session.controller.add_prebend("B01", 20)
        self.session.controller.reorder_operations(("B02.1","B01.1","B02.2","B01.2","B02.3"))
        gauge = BackgaugeModel2D(10,4,{"B02.1":BackgaugePosition2D(15,4),
                                       "B02.3":BackgaugePosition2D(28,9)},cad_geometry_enabled=True)
        self._round_trip(gauge)

    @skipUnless(App, "FreeCAD required")
    def test_native_save_reopen(self):
        self._round_trip(None)

    def _round_trip(self,gauge):
        with TemporaryDirectory() as folder:
            path = str(Path(folder)/"plan.FCStd")
            doc = App.newDocument()
            try:
                doc.addObject("Part::Feature", "Source").Shape = Part.makeBox(50, 25, 1)
                flat = doc.addObject("Part::Feature", "Body_Unfold")
                flat.Shape = Part.makeBox(50, 25, 1)
                flat.addProperty("App::PropertyLinkSub", "baseObject")
                flat.baseObject = (doc.Source, ["Face1"])
                doc.recompute()
                session = self.session
                session.unfold_data = NS(source_object="Source", unfold_object="Body_Unfold",
                    source_face="Face1", k_factor_standard="ansi", thickness_mm=1,
                    bends=[NS(bend_id=k, fold_angle_deg=90, radius_mm=1, inner_radius_mm=1,
                              thickness_mm=1, bend_allowance_mm=2, length_mm=50,
                              start_xyz=b.axis_xyz[0], end_xyz=b.axis_xyz[1])
                           for k,b in session.fold_state.bends.items()])
                payload = store.build_snapshot(session, doc, self.panel.tooling_setup, CycleConfig(),
                    "FULL_CYCLE", manual_prefix=session.bend_order,
                    manual_orientation_overrides={"B01": True},
                    operation_orientation_overrides={"B02.1": True, "B02.2": False})
                payload["tooling"]["operations"] = capture(self.panel)
                from freecad.bendseq.commands.pressbrake_2d import _SMBSFCStdSaveObserver
                from freecad.bendseq.commands.project_storage import project_storage_mixin
                from freecad.bendseq.commands.part_loading import part_loading_mixin
                from freecad.bendseq.commands.part_session import resolve_selected_unfold
                from freecad.bendseq.commands.workspace_commands import LoadPartCommand

                class Workspace(project_storage_mixin(_SMBSFCStdSaveObserver),
                                part_loading_mixin(Mock(), lambda *_: ("loaded", session, "Loaded"),
                                                   resolve_selected_unfold, Mock())):
                    pass

                panel = Workspace()
                panel.__dict__.update(vars(self.panel))
                panel._smbs_allow_auto_embed = True
                panel._smbs_document_name = doc.Name
                panel._smbs_fcstd_observer = None
                panel._selected_operation_weights = lambda: NS(to_dict=lambda: {})
                panel.cycle_config = CycleConfig()
                panel.execution_mode = "FULL_CYCLE"
                panel._manual_sequence_prefix = list(session.bend_order)
                panel._manual_orientation_selection = lambda order: {}
                panel._manual_orientation_order = ()
                panel._manual_orientation_overrides = {"B01": True}
                panel._manual_operation_orientation_overrides = {"B02.1": True, "B02.2": False}
                panel._fast_advisory_orientation_keys = set()
                panel.backgauge_model = gauge
                panel._current_clamp_config = lambda: None
                panel._last_manual_sequence_report = panel._embedded_diagnostics_history = None
                panel.retract_warning_checkbox = NS(isChecked=lambda: False)
                panel._saved_full_sequences = []
                panel._register_embedded_smbs_observer()
                try:
                    doc.recompute()
                    doc.saveAs(path)
                    self.assertIsNotNone(doc.getObject(store.OBJECT_NAME))
                    panel._manual_orientation_overrides["B01"] = False
                    doc.save()
                    payload["order"]["manual_orientation_overrides"]["B01"] = False
                finally:
                    App.removeDocumentObserver(panel._smbs_fcstd_observer)
                App.closeDocument(doc.Name)
                doc = App.openDocument(path)
                data = store.read_included_json(doc)
                order, prefix = store.validate_restore(data, session, doc)
                self.assertEqual(order, ("B02", "B01"))
                self.assertEqual(prefix, order)
                self.assertEqual(data["order"], payload["order"])
                session.controller.restore_operation_snapshot(data["order"]["operation_steps"])
                self.assertEqual(session.controller.operation_steps[0].target_angle_deg, 35)
                self.assertEqual(data["tooling"]["operations"], capture(self.panel))
                # Recreate the live controller as on loading a new part.
                session.controller = StagedBendSequenceController(session.fold_state)
                session.reset_all_bends = session.controller.reset
                session.set_bend_order = session.controller.set_bend_order
                panel._operation_overrides = {}
                panel._manual_sequence_prefix = []
                panel._manual_orientation_overrides = {}
                panel._manual_operation_orientation_overrides = {}
                panel.timer = NS(isActive=lambda: False)
                panel.playing = False
                panel._active_bend_length_mm = lambda: 50
                for field in ("_manual_preview_notice _backgauge_preview_cache _manual_3d_verdicts "
                              "_manual_retract_verdicts _clear_manual_check_feedback _conditional_bends_status "
                              "cycle_speed_spin set_cycle_config set_cycle_mode retract_warning_checkbox "
                              "_refresh_tooling_combos _ensure_press_cycle_controller _sync_tooling_to_active_bend "
                              "_populate_operations _configure_for_active_bend _draw_flat_pattern draw "
                              "physical_check_result").split():
                    setattr(panel, field, Mock())
                panel.backgauge_model = None
                session.part_label = "Test"
                # Exercise the activation path with real FreeCAD attachment IO.
                # Only the CAD-to-session build and GUI controls are substitutes.
                for field in ("mesh_show_collision_btn _set_task_result _finish_motion_trace "
                              "_stop_timer _close_tool_assembly_report _preview_3d "
                              "_update_tooling_status_label _set_playback_controls_enabled "
                              "_sync_manual_order_input _register_embedded_smbs_observer "
                              "status check_result _update_task_progress").split():
                    setattr(panel, field, Mock())
                panel.session = None
                panel._task_progress_busy = False
                panel._activated_unfold = None
                widgets = Mock()
                import FreeCADGui
                with patch.object(FreeCADGui, "updateGui", create=True):
                    self.assertTrue(LoadPartCommand._load_selected(
                        panel, doc, [doc.Body_Unfold], None, widgets))
                widgets.QMessageBox.warning.assert_not_called()
                self.assertEqual(panel._activated_unfold, doc.Body_Unfold)
                self.assertFalse(panel._activating_part)
                self.assertTrue(panel._smbs_allow_auto_embed, panel._smbs_auto_embed_error)
                if gauge is not None:
                    self.assertEqual(panel.backgauge_model.positions,gauge.positions)
                self.assertEqual(panel._manual_sequence_prefix, list(order))
                self.assertEqual(panel._manual_orientation_overrides, {"B01": False})
                self.assertEqual(panel._manual_operation_orientation_overrides,
                                 {"B02.1": True, "B02.2": False})
                self.assertEqual(session.controller.operation_snapshot(), data["order"]["operation_steps"])
                self.assertEqual(panel._operation_overrides["B02.1"].length_override_mm, 37.5)
                self.assertEqual(panel._auto_plan[1]["B02.2"].punch.tool_id, "P")
                from freecad.bendseq.commands import plan_recovery as recovery
                panel._staged_dnd_in_progress = False
                panel._operation_weights = {}
                panel.retract_warning_checkbox.isChecked.return_value = False
                panel._recovery_ready = True
                panel._recovery_key = recovery.edit_key(panel)
                with patch.object(recovery, "freecad_user_directory", return_value=Path(folder)):
                    draft = recovery.location(doc, "Body_Unfold")
                    original = Path(path).read_bytes()
                    panel._autosave_plan()
                    self.assertFalse(draft.exists())
                    panel._manual_orientation_overrides["B01"] = True
                    panel._recovery_timer = Mock()
                    observer = _SMBSFCStdSaveObserver(panel)
                    observer.slotDeletedDocument(NS(Name="Other"))
                    self.assertFalse(draft.exists())
                    App.addDocumentObserver(observer)
                    try:
                        App.closeDocument(doc.Name)
                    finally:
                        App.removeDocumentObserver(observer)
                    panel._recovery_timer.stop.assert_called_once()
                    doc = App.openDocument(path)
                    panel._activated_unfold = doc.Body_Unfold
                    self.assertTrue(draft.exists())
                    self.assertEqual(Path(path).read_bytes(), original)
                    self.assertIsNone(recovery.read(draft, "different revision"))
                    self.assertNotEqual(draft, recovery.location(doc, "Body_Unfold001"))
                    panel._manual_orientation_overrides.clear()
                    session.controller = StagedBendSequenceController(session.fold_state)
                    session.reset_all_bends = session.controller.reset
                    session.set_bend_order = session.controller.set_bend_order
                    panel._restore_embedded_smbs_json(doc)
                    self.assertEqual(panel._manual_orientation_overrides, {"B01": True})
                    self.assertEqual(panel._operation_overrides["B02.1"].length_override_mm, 37.5)
                    draft.write_bytes(b"bad")
                    session.controller = StagedBendSequenceController(session.fold_state)
                    session.reset_all_bends = session.controller.reset
                    session.set_bend_order = session.controller.set_bend_order
                    panel._restore_embedded_smbs_json(doc)
                    self.assertEqual(panel._manual_orientation_overrides, {"B01": False})
                doc.Source.Shape = Part.makeBox(52,25,1)
                with self.assertRaisesRegex(store.StaleGeometryError, "source_brep_sha256"):
                    store.validate_restore(data, session, doc)
                self.assertEqual(store.validate_restore(data, session, doc,
                                 accept_brep_change=True)[0], order)
                session.unfold_data.thickness_mm = 2
                with self.assertRaises(store.StaleGeometryError):
                    store.validate_restore(data, session, doc, accept_brep_change=True)
            finally:
                App.closeDocument(doc.Name)
