"""Named profiles apply through the live project path, not library defaults."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.commands.machine_profile_catalog import Catalogue, capture, apply, MachineProfilesCommand
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode


class Profiles(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.catalogue = Catalogue(Path(folder.name) / "config" / "machine_profiles.json")
        self.cfg = ClampConfig.from_defaults((-100., 100.))
        self.panel = NS(
            session=NS(part_label="Part A", controller=NS(operation_steps=(NS(operation_id="B01", bend_id="B01"),))),
            backgauge_model=BackgaugeModel2D(8., 10., {}, automatic=True),
            cycle_config=CycleConfig(), execution_mode=CycleExecutionMode.FULL_CYCLE,
            _project_clamp_config=self.cfg, _operation_overrides={},
            _program_meta={"material":"DC01", "axes":{}}, _auto_plan=None,
            timer=NS(isActive=lambda:False), playing=False, _task_progress_busy=False,
            tooling_setup=NS(tool_assembly=None), _conditional_bends_status={},
            _preview_3d=NS(_machine=NS(ram_mount_width=2000.)),
            _invalidate_mesh_evidence=Mock(), _set_operation_setups=Mock(),
            status=NS(setText=Mock()))
        self.panel._virtual_clamps = lambda: self.panel._project_clamp_config

    def test_roundtrip_edited_machine_no_shared_settings(self):
        a = capture(self.panel)
        self.catalogue.save("First", a)
        b = capture(self.panel)
        b["clamps"]["clamps"]["height_mm"] = 30.
        b["gauge"]["z_max_mm"] = 55.
        b["cycle"]["bend_rate_deg_s"] = 50.
        self.catalogue.save("Second", b)
        self.assertEqual(self.catalogue.read()["First"], a)
        with self.assertRaises(ValueError):
            self.catalogue.save("first", b)
        apply(self.panel, "Second", self.catalogue.read()["Second"])
        self.assertEqual(self.panel._project_clamp_config.height_mm, 30.)
        self.assertEqual(self.panel.backgauge_model.z_max_mm, 55.)
        self.assertEqual(self.panel.session.controller.speed_deg_per_sec, 50.)
        self.assertEqual(self.panel._program_meta, {"machine":"Second", "material":"DC01","axes":{}})
        self.panel._invalidate_mesh_evidence.assert_called_once()
        self.panel._set_operation_setups.assert_called_once_with({})
        self.assertEqual(self.catalogue.read()["Second"]["gauge"]["part_label"], "")
        self.catalogue.delete("Second")
        self.assertEqual(self.panel._project_clamp_config.height_mm, 30.)
        self.assertEqual(self.panel._program_meta["machine"], "Second")
        apply(self.panel, "First", self.catalogue.read()["First"])
        self.assertEqual(self.panel._project_clamp_config, self.cfg)
        self.assertEqual(self.panel.backgauge_model.z_max_mm, 20.)

    def test_part_targets_preserved_and_incompatible_profile_rejected(self):
        self.panel.backgauge_model = replace(self.panel.backgauge_model,
            automatic=False, positions={"B01":BackgaugePosition2D(40., 12.)}, part_label="Part A")
        a = capture(self.panel)
        self.assertEqual(a["gauge"]["positions"], {})
        self.assertEqual(a["gauge"]["part_label"], "")
        apply(self.panel, "Manual", a)
        self.assertEqual(self.panel.backgauge_model.positions["B01"].z_mm, 12.)
        previous = self.panel.backgauge_model
        a["gauge"]["z_max_mm"] = 8.
        with self.assertRaises(ValueError):
            apply(self.panel, "Restricted", a)
        self.assertIs(self.panel.backgauge_model, previous)
        self.assertEqual(self.panel._program_meta["machine"], "Manual")

    def test_pins_never_discarded_on_rejected_machine(self):
        pinned = NS(station_layout=None)
        self.panel._operation_overrides = {"B01":pinned}
        data = capture(self.panel)
        data["clamps"]["clamps"]["width_mm"] = 170.
        with self.assertRaises(ValueError):
            apply(self.panel, "Other", data)
        self.assertIs(self.panel._operation_overrides["B01"], pinned)
        self.assertEqual(self.panel._project_clamp_config, self.cfg)
        self.panel._invalidate_mesh_evidence.assert_not_called()

    def test_compatible_station_preserves_exact_bound_assets(self):
        from test_bcode import Mounting
        station = Mounting()
        station.setUp()
        setup = station.compile()
        self.panel._operation_overrides = {"B01": setup}
        self.panel._project_clamp_config = station.resources[0][0]
        self.panel._preview_3d._machine.ram_mount_width = 1300.
        data = capture(self.panel)
        data["clamps"]["clamps"]["height_mm"] = 35.
        # Neither the shared library nor the isolated portable files are
        # reopened. The station retains the very same bound profile objects.
        with patch("freecad.bendseq.bcode.stations.stock", side_effect=AssertionError("stock lookup")):
            apply(self.panel, "Compatible", data)
        updated = self.panel._operation_overrides["B01"]
        self.assertIs(updated.punch, setup.punch)
        self.assertIs(updated.die, setup.die)
        self.assertIs(updated.station_layout.profiles, setup.station_layout.profiles)
        self.assertIs(updated.station_layout.sources, setup.station_layout.sources)
        self.assertEqual(updated.station_layout.config.height_mm, 35.)
        invalid = capture(self.panel)
        invalid["clamps"]["clamps"]["positions_mm"] = [-100.,100.]
        with self.assertRaises(ValueError):
            apply(self.panel, "Incompatible", invalid)
        self.assertIs(self.panel._operation_overrides["B01"], updated)

    def test_invalid_catalogue_never_overwritten(self):
        self.catalogue.path.parent.mkdir(parents=True)
        self.catalogue.path.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.catalogue.save("First", capture(self.panel))
        self.assertEqual(self.catalogue.path.read_bytes(), b"bad")

    def test_menu_command_opens_editor_for_committed_part(self):
        with patch("freecad.bendseq.commands.workspace_commands._loaded_workspace", return_value=self.panel), \
                patch("freecad.bendseq.commands.workspace_runtime._qt", return_value=(None,None,"QtWidgets")), \
                patch("freecad.bendseq.commands.machine_profile_catalog.show") as show:
            self.assertTrue(MachineProfilesCommand().IsActive())
            MachineProfilesCommand().Activated()
            show.assert_called_once_with(self.panel, "QtWidgets")

    def test_selected_profile_roundtrips_in_bcode_and_embedded_project(self):
        from test_pdf_folded_dimension import _sheet
        from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        from freecad.bendseq.bcode.generator import generate
        from freecad.bendseq.bcode import dumps, loads
        from freecad.bendseq.bcode.runtime import resolve_settings
        from freecad.bendseq.bcode.embedded import project

        state, _, contours = _sheet(angle=90, pitch=30, edge=70)
        ctrl = StagedBendSequenceController(state, order=["B02", "B01"])
        panel = self.panel
        panel.session = NS(controller=ctrl, fold_state=state, panel_vertices_xy=contours,
                           part_label="trial", unfold_data=NS())
        panel.tooling_setup = ToolingSetup2D()
        panel._operation_tools = dict
        panel._effective_operation_orientation_map = dict
        panel._manual_operation_orientation_overrides = {}
        panel._manual_orientation_overrides = {}
        panel._fast_advisory_orientation_keys = set()
        panel._operation_checks = {}
        data = capture(panel)
        data["cycle"]["bend_rate_deg_s"] = 80.
        data["gauge"]["z_max_mm"] = 65.
        apply(panel, "Machine A", data)
        original = generate(panel, proof=False)
        program = loads(dumps(original))
        self.assertEqual(program.machine, "Machine A")
        self.assertEqual(resolve_settings(program), (self.cfg, panel.execution_mode, panel.cycle_config))
        self.assertEqual(program.gauge["z_max_mm"], 65.)
        self.assertTrue(all(op.collision == "UNCHECKED" for op in program.operations))
        self.assertEqual([op.bend for op in program.operations], ["B02", "B01"])
        snapshot = dict(order=dict(bend_ids=["B01", "B02"], manual_prefix=[]),
                        simulation={}, tooling={}, bcode=dumps(program))
        payload = project(snapshot, panel.session)
        self.assertEqual(payload["tooling"]["clamps"], program.clamps)
        self.assertEqual(payload["tooling"]["program_meta"]["machine"], "Machine A")
        self.assertEqual(payload["simulation"]["execution_mode"], panel.execution_mode.value)


try:
    from PySide2 import QtCore, QtWidgets
except ImportError:
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        QtWidgets = None


from unittest import skipIf
@skipIf(QtWidgets is None, "requires Qt")
class ProfileDialog(TestCase):
    def test_menu_opens_catalogue_and_applies_selected_profile(self):
        import os
        from freecad.bendseq.ui.localization import tr
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        fixture = Profiles()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        panel = QtWidgets.QWidget()
        self.addCleanup(panel.close)
        for key, value in vars(fixture.panel).items():
            setattr(panel, key, value)
        panel._virtual_clamps = lambda: panel._project_clamp_config
        data = capture(panel)
        data["cycle"]["bend_rate_deg_s"] = 70.
        fixture.catalogue.save("Second", data)
        errors = []

        def click_apply():
            dlg = app.activeModalWidget()
            try:
                self.assertIsNotNone(dlg)
                self.assertEqual(dlg.windowTitle(), tr("machine_profiles"))
                combo = dlg.findChild(QtWidgets.QComboBox)
                self.assertEqual(combo.currentText(), "Second")
                button = next(b for b in dlg.findChildren(QtWidgets.QPushButton) if b.text()==tr("apply"))
                button.click()
            except Exception as exc:
                errors.append(exc)
                if dlg:
                    dlg.reject()

        with patch("freecad.bendseq.commands.workspace_commands._loaded_workspace", return_value=panel), \
                patch("freecad.bendseq.commands.workspace_runtime._qt", return_value=(QtCore,None,QtWidgets)), \
                patch("freecad.bendseq.commands.machine_profile_catalog.Catalogue", return_value=fixture.catalogue):
            QtCore.QTimer.singleShot(0, click_apply)
            MachineProfilesCommand().Activated()
        self.assertEqual(errors, [])
        self.assertEqual(panel._program_meta["machine"], "Second")
        self.assertEqual(panel.cycle_config.bend_rate_deg_s, 70.)

    def test_editor_modifies_detached_profile_fields(self):
        import os
        from freecad.bendseq.commands.machine_profile_catalog import edit_profile
        from freecad.bendseq.ui.localization import tr
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        fixture = Profiles()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        panel = QtWidgets.QWidget()
        self.addCleanup(panel.close)
        original = capture(fixture.panel)
        errors = []

        def edit_and_save():
            dlg = app.activeModalWidget()
            try:
                self.assertIsNotNone(dlg)
                tabs = dlg.findChild(QtWidgets.QTabWidget)
                self.assertEqual(tabs.count(), 3)
                for page, title, value in ((0, "height", "42.5"),
                                           (1, "gauge_z_max", "70"),
                                           (2, "bend_rate_s", "50")):
                    layout = tabs.widget(page).layout()
                    for row in range(layout.rowCount()):
                        label = layout.itemAt(row, QtWidgets.QFormLayout.LabelRole)
                        if label and label.widget().text() == tr(title):
                            layout.itemAt(row, QtWidgets.QFormLayout.FieldRole).widget().setText(value)
                            break
                    else:
                        raise AssertionError(title)
                dlg.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Save).click()
            except Exception as exc:
                errors.append(exc)
                if dlg:
                    dlg.reject()
        QtCore.QTimer.singleShot(0, edit_and_save)
        edited = edit_profile(panel, QtWidgets, original)
        self.assertEqual(errors, [])
        self.assertIsNotNone(edited)
        self.assertEqual(edited["clamps"]["clamps"]["height_mm"], 42.5)
        self.assertEqual(edited["gauge"]["z_max_mm"], 70.)
        self.assertEqual(edited["cycle"]["bend_rate_deg_s"], 50.)
        self.assertEqual(original, capture(fixture.panel))
