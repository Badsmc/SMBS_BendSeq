"""Adversarial and native recovery regression tests; never overwrite a valid plan."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import json

import test_operation_storage as fixtures
from test_pdf_folded_dimension import _sheet
from freecad.bendseq.bcode import Operation, Piece, Program, Station, dumps, loads
from freecad.bendseq.bcode.embedded import project
from freecad.bendseq.bcode.generator import generate, signature
from freecad.bendseq.bcode.interpreter import apply
from freecad.bendseq.bcode.machine_profiles import program_machine
from freecad.bendseq.bcode.tool_references import capture, reference, verify
from freecad.bendseq.bcode.workspace import evidence
from freecad.bendseq.commands.operation_storage import restore
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.integration import fcstd_session_store as store
from freecad.bendseq.commands import plan_recovery as recovery
from freecad.bendseq.ui.program_window import prepare_workspace_close


class Validation(TestCase):
    def setUp(self):
        self.fixture = fixtures.ProjectPlan()
        self.fixture.setUp()
        self.session = self.fixture.session
        data = {"unfold_object": "Unfold", "source_object": "Source"}
        self.geom = {"sha256": store._sha(store._json_bytes(data)), "data": data}
        with patch.object(store, "geometry_manifest", return_value=self.geom):
            self.payload = store.build_snapshot(self.session, NS(), self.fixture.panel.tooling_setup,
                                                fixtures.CycleConfig(), "FULL_CYCLE")

    def test_native_duplicate_nonfinite_bad_bcode_rejected_before_save(self):
        raw = store._json_bytes(self.payload)
        duplicate = raw.replace(b'"schema":', b'"schema":"other","schema":', 1)
        nonfinite = raw.rstrip()[:-1] + b', "extra": 1e309}'
        for malformed in (duplicate, nonfinite, store._json_bytes(dict(self.payload, bcode="invalid"))):
            with self.subTest(malformed=malformed[-100:]), self.assertRaises(store.EmbeddedSessionError):
                store.decode_snapshot(malformed)

    def test_bad_legacy_timeline_does_not_mutate_existing_controller(self):
        previous = self.session.controller.operation_snapshot()
        payload = json.loads(store._json_bytes(self.payload))
        payload["order"]["operation_steps"][-1]["target_angle_deg"] = 42.
        with patch.object(store, "geometry_manifest", return_value=self.geom):
            with self.assertRaisesRegex(store.EmbeddedSessionError, "Invalid stored staged timeline"):
                store.validate_restore(payload, self.session, NS())
        self.assertEqual(self.session.controller.operation_snapshot(), previous)

    def test_explicit_gauge_and_station_validation_is_shared(self):
        model = BackgaugeModel2D(10, 4, {}, cad_geometry_enabled=True,
                                 fixed_spacing_mm=40, z_min_mm=-5, z_max_mm=5)
        op = Operation("B01", "B01", 90, axes={"X": 12., "R": 6.})
        program = Program((op,), gauge=model.to_dict())
        with self.assertRaisesRegex(ValueError, "BACKGAUGE"):
            program_machine(program)
        wrong_spacing = replace(op, axes={"X": 12., "R": 2., "Z1": -10., "Z2": 10.})
        with self.assertRaisesRegex(ValueError, "Z1 / Z2"):
            program_machine(replace(program, operations=(wrong_spacing,)))
        with self.assertRaisesRegex(ValueError, "REAR_FRAME"):
            dumps(replace(program, operations=(replace(op, rear_frame=True),)))
        layout = Station("A", 0., (-100., 100.), (Piece("punch", "P", 0., 200.),
                                                     Piece("die", "D", 0., 200.)))
        with self.assertRaisesRegex(ValueError, "active tooling"):
            dumps(Program((replace(op, station="A", punch="other", die="D"),), (layout,)))

    def test_dirty_discard_and_failed_autosave_prevent_close(self):
        session = object()
        page = NS(session=session, dirty=True)
        panel = NS(session=session, _program_pages=[page], _autosave_plan=Mock())
        box = NS(Yes=1, No=2, question=Mock(return_value=2))
        with patch("freecad.bendseq.commands.workspace_runtime._qt", return_value=(None, None, NS(QMessageBox=box))):
            self.assertFalse(prepare_workspace_close(panel))
            panel._autosave_plan.assert_not_called()
            box.question.return_value = box.Yes
            panel._autosave_plan.return_value = False
            self.assertFalse(prepare_workspace_close(panel))
            self.assertTrue(page.dirty)
            panel._autosave_plan.return_value = None  # disabled / already saved
            self.assertTrue(prepare_workspace_close(panel))

    def test_proof_validity_changes_cached_program_evidence(self):
        panel = NS(_operation_checks={"B01":("clear", "")}, _mesh_collision_identity=object())
        panel._current_mesh_evidence = Mock(return_value=True)
        before = evidence(panel)
        panel._current_mesh_evidence.return_value = False
        self.assertNotEqual(before, evidence(panel))
        evidence(panel, content=True)
        panel._current_mesh_evidence.assert_called_with(content=True)
        del panel._current_mesh_evidence
        self.assertFalse(evidence(panel)[1])


@skipUnless(fixtures.App, "requires FreeCAD")
class NativeStability(TestCase):
    def test_two_independent_programs_stations_and_adversarial_save(self):
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.bcode.stations import stock
        app = fixtures.App
        doc = app.newDocument()
        with TemporaryDirectory() as folder:
            try:
                root = Path(folder) / "library"
                for recipe in starter_recipes():
                    if recipe.tool_id in {"SMBS_DEMO_P88", "SMBS_DEMO_V10"}:
                        path = create_tool(recipe, root)
                        write_inventory(path, [dict(length_mm=200, quantity=1)])
                lib = ToolLibrary25D(root)
                profiles, counts = stock(lib)
                cfg = ClampConfig.from_defaults((-600.,-400.,-200.,0.,200.,400.,600.,800.))
                pieces = tuple(replace(p, x=-300.) for p in counts)
                layout = Station("Station", -300., cfg.centres_mm, pieces)
                refs, memo = {}, {}
                capture(profiles.values(), refs, memo)
                punch, die = layout.active("punch")[0], layout.active("die")[0]
                doc.addObject("Part::Feature", "Source").Shape = fixtures.Part.makeBox(50, 25, 1)
                for name in ("Unfold", "Unfold001", "Unfold002"):
                    doc.addObject("Part::Feature", name).Shape = doc.Source.Shape.copy()
                doc.recompute()

                def plan(name, angle):
                    state, _, contours = _sheet(angle=90, pitch=30, edge=70)
                    ctrl = StagedBendSequenceController(state, order=["B02", "B01"])
                    ctrl.add_prebend("B01", angle, append=True)
                    session = NS(controller=ctrl, fold_state=state, canonical_order=ctrl.canonical_order,
                                 bend_order=ctrl.order, panel_vertices_xy=contours, part_label=name)
                    session.unfold_data = NS(source_object="Source", unfold_object=name,
                        source_face="Face1", k_factor_standard="ansi", thickness_mm=1.5,
                        bends=[NS(bend_id=k, fold_angle_deg=b.angle_deg, radius_mm=b.bend_zone.inner_radius_mm,
                                  inner_radius_mm=b.bend_zone.inner_radius_mm,
                                  thickness_mm=b.bend_zone.thickness_mm,
                                  bend_allowance_mm=b.bend_zone.bend_allowance_mm,
                                  length_mm=25., start_xyz=b.axis_xyz[0], end_xyz=b.axis_xyz[1])
                               for k,b in state.bends.items()])
                    gauge = BackgaugeModel2D(10, 4, {}, cad_geometry_enabled=True, fixed_spacing_mm=40.)
                    ops = tuple(Operation(step.operation_id, step.bend_id, step.target_angle_deg, step.kind,
                                          rotate=180, lock_rotation=True, station=layout.name,
                                          punch=punch.tool, die=die.tool, virtual=False,
                                          axes={"X": 18., "R": 1., "Z1": -20., "Z2": 20.})
                                for step in ctrl.operation_steps)
                    program = Program(ops, (layout,), geometry=signature(session),
                                      gauge=gauge.to_dict(), clamps=cfg.to_dict(), tool_refs=refs)
                    payload = store.build_snapshot(session, doc, ToolingSetup2D(), fixtures.CycleConfig(),
                                                   "FULL_CYCLE")
                    payload["bcode"] = dumps(program)
                    return session, payload

                first_session, first = plan("Unfold", 25.)
                second_session, second = plan("Unfold001", 40.)
                store.write_included_json(doc, first)
                first_revision = recovery.revision(doc, "Unfold")
                store.write_included_json(doc, second)
                old_revision = recovery.revision(doc, "Unfold001")
                with self.assertRaises(store.EmbeddedSessionError):
                    store.write_included_json(doc, dict(second, bcode="invalid"))
                self.assertEqual(recovery.revision(doc, "Unfold001"), old_revision)

                # Damaged first slot must never be treated as another Unfold.
                primary = doc.getObject(store.OBJECT_NAME)
                primary.PayloadSHA256 = "0"*64
                _, third = plan("Unfold002", 30.)
                store.write_included_json(doc, third)
                self.assertEqual(primary.PayloadSHA256, "0"*64)
                with self.assertRaises(store.EmbeddedSessionError):
                    store.read_included_json(doc, "Unfold")
                primary.PayloadSHA256 = first_revision
                filename = str(Path(folder) / "plans.FCStd")
                doc.recompute()
                doc.saveAs(filename)
                app.closeDocument(doc.Name)
                doc = app.openDocument(filename)

                for session, name, angle in ((first_session, "Unfold", 25.), (second_session, "Unfold001", 40.)):
                    raw = store.read_included_json(doc, name)
                    store.validate_restore(raw, session, doc)
                    projected = store.decode_snapshot(store._json_bytes(project(raw, session)))
                    steps = projected["order"]["operation_steps"]
                    self.assertEqual(next(s["target_angle_deg"] for s in steps if s["kind"]=="PREBEND"), angle)
                    self.assertEqual(set(projected["tooling"]["program_meta"]["axes"]),
                                     {s["operation_id"] for s in steps})
                    panel = NS(session=session, tooling_setup=ToolingSetup2D(), tool_library=lib,
                               _virtual_clamps=lambda: cfg, _tool_plan_key=lambda: "key")
                    warnings = []
                    restore(panel, projected["tooling"]["operations"], warnings)
                    self.assertFalse(warnings)
                    self.assertTrue(all(x.station_layout.layout == layout
                                        for x in panel._operation_overrides.values()))
                self.assertEqual(recovery.revision(doc, "Unfold"), first_revision)

                # Catalogue JSON changed under the same native CAD identity.
                actual = next(p for p in profiles.values() if p.tool_id == punch.tool)
                lib.save_tool(actual, overwrite=True)
                actual = lib.load_tool(actual.tool_id, actual.kind, use_cache=False)
                original = reference(actual)
                legacy = {key: val for key, val in original.items() if key != "catalogue_sha256"}
                verify(actual, legacy)  # previous 1.0 generated binding
                catalogue = Path(actual.source_file).with_suffix(".profile25d.json")
                raw = json.loads(catalogue.read_text())
                raw["name"] = "modified catalogue"
                catalogue.write_text(json.dumps(raw))
                with self.assertRaisesRegex(ValueError, "modified profile"):
                    verify(actual, original)
            finally:
                app.closeDocument(doc.Name)
