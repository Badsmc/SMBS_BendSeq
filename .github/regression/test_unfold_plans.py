"""Regression checks for independent plans and crash-safe local backups."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_operation_storage as fixtures
from freecad.bendseq.commands import plan_recovery as recovery
from freecad.bendseq.integration import fcstd_session_store as store


class Recovery(TestCase):
    def test_mount_and_clamps_change_recovery_key_in_place(self):
        from unittest.mock import MagicMock
        panel = MagicMock()
        setup = NS(punch=NS(punch_reversed=False), station_layout=NS(layout=(100,300)))
        panel._operation_overrides = {"B01":setup}
        original = recovery.edit_key(panel)
        self.assertEqual(original, recovery.edit_key(panel))
        setup.punch.punch_reversed = True
        turned = recovery.edit_key(panel)
        self.assertNotEqual(original, turned)
        setup.station_layout.layout = (60,300)
        self.assertNotEqual(turned, recovery.edit_key(panel))

    def test_interrupted_write_retains_last_valid_copy(self):
        with TemporaryDirectory() as folder, patch.object(recovery, "decode_snapshot", return_value={}):
            path = Path(folder) / "backup"
            recovery.save(path, {"plan": 1}, "A")
            original = path.read_bytes()
            with patch.object(recovery.os, "replace", side_effect=OSError), self.assertRaises(OSError):
                recovery.save(path, {"plan": 2}, "A")
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.read_bytes(), original)
            path.write_bytes(original[:-1])
            with self.assertRaises(ValueError):
                recovery.read(path, "A")

    @skipUnless(fixtures.App, "requires FreeCAD")
    def test_two_unfolds_in_one_fcstd(self):
        app = fixtures.App
        fixture = fixtures.ProjectPlan()
        fixture.setUp()
        session = fixture.session
        with TemporaryDirectory() as folder:
            filename = str(Path(folder) / "two.FCStd")
            doc = app.newDocument()
            try:
                doc.addObject("Part::Feature", "Source").Shape = fixtures.Part.makeBox(50, 25, 1)
                for name in ("Unfold", "Unfold001"):
                    doc.addObject("Part::Feature", name).Shape = doc.Source.Shape.copy()
                doc.recompute()
                def write(name, turn):
                    session.unfold_data = NS(source_object="Source", unfold_object=name,
                        source_face="Face1", k_factor_standard="ansi", thickness_mm=1,
                        bends=[NS(bend_id=k, fold_angle_deg=90, radius_mm=1, inner_radius_mm=1,
                                  thickness_mm=1, bend_allowance_mm=2, length_mm=50,
                                  start_xyz=b.axis_xyz[0], end_xyz=b.axis_xyz[1])
                               for k,b in session.fold_state.bends.items()])
                    payload = store.build_snapshot(session, doc, fixture.panel.tooling_setup,
                        fixtures.CycleConfig(), "FULL_CYCLE", manual_prefix=session.bend_order,
                        manual_orientation_overrides={"B01": turn})
                    store.write_included_json(doc, payload)

                write("Unfold", True)
                first = recovery.revision(doc, "Unfold")
                self.assertIsNone(store.read_included_json(doc, "Unfold001"))
                self.assertEqual(recovery.revision(doc, "Unfold001"), "")
                write("Unfold001", True)
                write("Unfold001", False)
                doc.recompute()
                doc.saveAs(filename)
                app.closeDocument(doc.Name)
                doc = app.openDocument(filename)
                self.assertEqual(first, recovery.revision(doc, "Unfold"))
                for name, turn in (("Unfold", True), ("Unfold001", False)):
                    data = store.read_included_json(doc, name)
                    self.assertEqual(data["geometry"]["data"]["unfold_object"], name)
                    self.assertEqual(data["order"]["manual_orientation_overrides"]["B01"], turn)
            finally:
                app.closeDocument(doc.Name)
