"""Old generated offline programs must never use newly edited CAD or stock."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.bcode import dumps, loads, to_json
from freecad.bendseq.bcode.generator import generate
from freecad.bendseq.bcode.interpreter import apply
from freecad.bendseq.bcode.tool_references import reference, capture, verify_live
from freecad.bendseq.bcode.editing import update, move
from freecad.bendseq.bcode.embedded import project
from freecad.bendseq.commands.operation_storage import restore, capture as native_capture, UnavailablePair
from freecad.bendseq.core.kinematics2d.tooling_25d import (
    ToolKind, ToolingSetup2D, ValidationStatus,
)
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController


class Profile(NS):
    def to_dict(self):
        return dict(tool_id=self.tool_id, source_file=self.source_file,
                    geometry=self.geometry, metrics={"time": self.time},
                    punch_reversed=self.punch_reversed)


def profile(folder, ident, kind):
    path = folder / (ident + ".step")
    path.write_bytes(b"geometry A")
    return Profile(tool_id=ident, name=ident, kind=kind, source_file=str(path),
                   geometry=[1, 2, 3], time=10, punch_reversed=False,
                   length_mm=200., validation_status=ValidationStatus.GEOMETRY_VERIFIED)


class References(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.punch = profile(self.folder, "P", ToolKind.PUNCH)
        self.die = profile(self.folder, "D", ToolKind.DIE)
        from test_pdf_folded_dimension import _sheet
        state, _, contours = _sheet(angle=90, pitch=30, edge=70)
        ctrl = StagedBendSequenceController(state, order=["B02", "B01"])
        session = NS(controller=ctrl, fold_state=state, panel_vertices_xy=contours,
                     graph=state.graph, fixed_panel=state.fixed_panel, part_label="test")
        setup = ToolingSetup2D(punch=self.punch, die=self.die,
                               match_active_bend_length=True, visible=True)
        profiles = {p.tool_id: p for p in (self.punch, self.die)}
        self.panel = NS(session=session, tooling_setup=setup, _operation_overrides={},
                        _task_progress_busy=False, playing=False, _manual_selection_enabled=False,
                        _current_clamp_config=lambda: None, _virtual_clamps=lambda: None,
                        _operation_tools=lambda: {}, _tool_plan_key=lambda: "key",
                        _manual_operation_orientation_overrides={},
                        _manual_orientation_overrides={}, _effective_operation_orientation_map=lambda: {},
                        _fast_advisory_orientation_keys=set(), _on_staged_plan_changed=Mock(),
                        _stop_timer=Mock(), backgauge_model=None,
                        tool_library=NS(load_tool=lambda key, *a, **k: profiles[key]))

    def test_roundtrip_and_same_id_changes_fail_atomically(self):
        panel = self.panel
        original = panel.session.controller
        plan = generate(panel)
        for encoder in (dumps, to_json):
            self.assertEqual(loads(encoder(plan)), plan)
        self.assertEqual(plan.tool_refs["punch"]["P"], reference(self.punch))
        target = Path(self.punch.source_file)
        target.write_bytes(b"geometry B")
        with self.assertRaisesRegex(ValueError, "Missing or modified profile: P"):
            apply(panel, loads(dumps(plan)))
        with self.assertRaisesRegex(ValueError, "changed"):
            verify_live(plan, {}, panel.tooling_setup)
        self.assertIs(panel.session.controller, original)
        panel._stop_timer.assert_not_called()
        target.write_bytes(b"geometry A")
        self.punch.geometry = [1, 2, 4]
        with self.assertRaisesRegex(ValueError, "Missing or modified profile: P"):
            apply(panel, plan)
        self.punch.geometry = [1, 2, 3]
        apply(panel, plan)
        panel._on_staged_plan_changed.assert_called_once()

    def test_live_recompile_and_mount_copy_do_not_rebind_file(self):
        from copy import copy
        panel = self.panel
        original = generate(panel)
        target = Path(self.punch.source_file)
        target.write_bytes(b"geometry B")
        with self.assertRaisesRegex(ValueError, "reselect tool"):
            generate(panel)
        turned = copy(self.punch)
        turned.punch_reversed = True
        panel.tooling_setup = replace(panel.tooling_setup, punch=turned)
        with self.assertRaisesRegex(ValueError, "reselect tool"):
            generate(panel)
        # Native recovery remains bound to the old revision rather than
        # replacing fingerprints when the author changes another edit.
        panel._station_tools = lambda: {}
        saved = native_capture(panel)["B01"]
        self.assertEqual(saved["punch"], original.tool_refs["punch"]["P"])
        # Explicit library reload produces a fresh profile object.
        fresh = Profile(**{k: v for k, v in vars(turned).items()
                           if k != "_bendseq_bcode_binding"})
        panel.tooling_setup = replace(panel.tooling_setup, punch=fresh)
        self.assertNotEqual(generate(panel).tool_refs["punch"]["P"], original.tool_refs["punch"]["P"])

    def test_generated_toolless_program_does_not_inherit_current_pair(self):
        panel = self.panel
        bound = generate(panel)
        empty = replace(bound, operations=tuple(replace(op, punch="", die="", pinned=False)
                                               for op in bound.operations), tool_refs={})
        original = dict(order=dict(bend_ids=["B01","B02"], manual_prefix=[]),
                        simulation={}, tooling={}, bcode=dumps(empty))
        rows = project(original, panel.session)["tooling"]["operations"]
        self.assertEqual(set(rows), {"B01", "B02"})
        self.assertTrue(all(row["punch"] is None and row["die"] is None for row in rows.values()))
        apply(panel, empty)
        retained = panel._on_staged_plan_changed.call_args.kwargs["retained_tools"]
        self.assertEqual(set(retained), set(rows))
        self.assertTrue(all(x.punch is None and x.die is None for x in retained.values()))

    def test_path_timing_and_mount_independent_stock_sensitive(self):
        source = self.folder / "P.FCStd"
        source.write_bytes(b"cad")
        stock = source.with_suffix(".tooling.json")
        stock.write_bytes(b"stock A")
        self.punch.source_file = str(source)
        first = reference(self.punch)
        new_folder = self.folder / "moved"
        new_folder.mkdir()
        moved = new_folder / source.name
        moved.write_bytes(source.read_bytes())
        moved.with_suffix(".tooling.json").write_bytes(stock.read_bytes())
        self.punch.source_file = str(moved)
        self.punch.time = 123456
        self.punch.punch_reversed = True
        self.assertEqual(reference(self.punch), first)
        moved.with_suffix(".tooling.json").write_bytes(b"stock B")
        self.assertNotEqual(reference(self.punch), first)

    def test_native_embedded_default_roundtrip_retains_missing_reference(self):
        panel = self.panel
        plan = generate(panel)
        payload = dict(order=dict(bend_ids=["B01", "B02"], manual_prefix=[]),
                       simulation={}, tooling={}, bcode=dumps(plan))
        rows = project(payload, panel.session)["tooling"]["operations"]
        self.assertEqual(set(rows), {"B01", "B02"})
        self.assertEqual(rows["B01"]["die"], plan.tool_refs["die"]["D"])
        Path(self.die.source_file).write_bytes(b"geometry B")
        warnings = []
        restore(panel, rows, warnings)
        self.assertTrue(warnings)
        unavailable = panel._auto_plan[1]["B01"]
        self.assertIsInstance(unavailable, UnavailablePair)
        self.assertFalse(unavailable.visible)
        panel._operation_tools = lambda: panel._auto_plan[1]
        self.assertEqual(native_capture(panel)["B01"], rows["B01"])

    def test_reject_same_id_conflicting_bound_profiles(self):
        clone = Profile(**vars(self.punch))
        clone.geometry = [4, 5, 6]
        with self.assertRaisesRegex(ValueError, "Conflicting tool revisions"):
            capture((self.punch, clone), {}, {})

    def test_draft_edit_keeps_unaffected_prefix_evidence(self):
        plan = generate(self.panel)
        first = replace(plan.operations[0], collision="clear", gauge_sample={"X": 5.})
        plan = replace(plan, operations=(first, plan.operations[1]))
        edited = update(plan, 1, {"rotate": 180}, {}, plan.material, plan.machine)
        self.assertEqual(edited.operations[0], first)
        self.assertEqual(edited.operations[1].collision, "UNCHECKED")
        moved = move(plan, 1, -1)
        self.assertTrue(all(op.collision == "UNCHECKED" for op in moved.operations))
