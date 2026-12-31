"""One native preference system, independent CNC and folding controls."""
from unittest import TestCase
from unittest.mock import patch
from freecad.bendseq.folding_brake import preferences as prefs
from freecad.bendseq.folding_brake.kinematics import cycle
from freecad.bendseq.folding_brake.workspace import timed_cycle


class Group(dict):
    GetInt = GetFloat = GetBool = GetString = dict.get
    SetInt = SetFloat = SetBool = SetString = dict.__setitem__


class FoldingPreferencesTests(TestCase):
    def setUp(self):
        self.groups = {
            "Simulation": Group(bend_rate_deg_s=120.0),
            "Mesh": Group(BudgetSeconds=75),
            "FoldingPreview": Group(SideTransparency=73),
        }
        stub = patch.object(prefs, "_group", side_effect=lambda name: self.groups.setdefault(name, Group()))
        stub.start()
        self.addCleanup(stub.stop)

    def test_migration_persistence_and_independent_defaults(self):
        self.assertEqual(prefs.simulation_settings(), prefs.SimulationSettings(120.,120.,60.))
        self.assertEqual(prefs.collision_settings(), prefs.CollisionSettings(75,5.))
        self.assertEqual(prefs.side_transparency(),73)
        self.groups["Simulation"]["bend_rate_deg_s"]=180.
        self.groups["Mesh"]["BudgetSeconds"]=30
        self.assertEqual(prefs.simulation_settings().bend_rate,120.)
        self.assertEqual(prefs.collision_settings().seconds,75)
        prefs.save_simulation(prefs.SimulationSettings(135.,180.,45.))
        prefs.save_collision(prefs.CollisionSettings(90,2.5))
        prefs.save_side_transparency(0)
        self.assertEqual(prefs.simulation_settings(),prefs.SimulationSettings(135.,180.,45.))
        self.assertEqual(prefs.collision_settings(),prefs.CollisionSettings(90,2.5))
        self.assertEqual(prefs.side_transparency(),0)
        self.assertEqual(self.groups["Simulation"],{"bend_rate_deg_s":180.})
        self.assertEqual(self.groups["Mesh"],{"BudgetSeconds":30})

    def test_invalid_stored_values(self):
        prefs.simulation_settings()
        prefs.collision_settings()
        self.groups["FoldingSimulation"].update(BendRate=float("nan"),ReturnRate=-2.,ClampRate=0.)
        self.groups["FoldingCollision"].update(BudgetSeconds=0,StepDeg=20.)
        self.groups["FoldingPreview"]["SideTransparency"]=101
        self.assertEqual(prefs.simulation_settings(),prefs.SimulationSettings())
        self.assertEqual(prefs.collision_settings(),prefs.CollisionSettings())
        self.assertEqual(prefs.side_transparency(),80)

    def test_motion_rates_influence_only_timing_not_pose(self):
        path=cycle(0,90,46,5)
        default=timed_cycle(path,90,90,60)
        fast=timed_cycle(path,180,180,120)
        self.assertEqual(len(default),len(path))
        self.assertAlmostEqual(default[-1],2*fast[-1],places=6)
        for key in ("folding_return_rate_s","folding_clamp_rate_mm_s",
                    "folding_sample_step_deg","folding_collision_settings_hint"):
            from freecad.bendseq.ui.localization import tr,_SUPPORTED
            for lang in _SUPPORTED:
                self.assertNotEqual(tr(key,language=lang),key)

    def test_native_pages_apply_cancel_reopen(self):
        try:
            import FreeCAD
            from freecad.bendseq.commands.workspace_runtime import _qt
            _,_,qt=_qt()
        except (ImportError,OSError):
            self.skipTest("Native FreeCAD Qt unavailable")
        if qt.QApplication.instance() is None:
            self.skipTest("Qt host unavailable")
        from types import SimpleNamespace
        from unittest.mock import Mock
        from freecad.bendseq.ui import workbench_preferences as sim, mesh_preferences as mesh
        mode=Mock(reviewing=False,busy=False)
        panel=SimpleNamespace(_closing=False,_folding_mode=mode,
            _mesh_sheet_transparency=35,_mesh_tool_transparency=55,
            _mesh_grouped=True,_mesh_collision_index=None,_collision_display_active=False,
            apply_simulation_preferences=Mock())
        with patch.object(sim,"_group",return_value=self.groups["Simulation"]), \
             patch.object(mesh,"_group",return_value=self.groups["Mesh"]), \
             patch.object(mesh,"mesh_grouped_view",return_value=True), \
             patch.object(mesh,"save_mesh_grouped_view"), \
             patch.object(FreeCAD,"saveParameter"), \
             patch("freecad.bendseq.commands.workspace_windows.get_workspace_widget",return_value=panel):
            page=sim.SimulationPreferences()
            page.folding_inputs["return_rate"].setValue(210.)
            page.folding_side.setValue(30)
            page.saveSettings()
            mode.apply_preview_preferences.assert_called_once_with(prefs.SimulationSettings(120.,210.,60.),30)
            panel.apply_simulation_preferences.assert_not_called()
            self.assertEqual(self.groups["Simulation"]["bend_rate_deg_s"],120.)
            page.folding_inputs["return_rate"].setValue(333.)
            page.loadSettings()
            self.assertEqual(page.folding_inputs["return_rate"].value(),210.)
            reopened_sim=sim.SimulationPreferences()
            self.assertEqual(reopened_sim.folding_side.value(),30)
            collision=mesh.CollisionPreferences()
            collision.folding_step.setValue(2.5)
            collision.folding_budget.setValue(150)
            collision.saveSettings()
            mode.apply_collision_preferences.assert_called_once_with(prefs.CollisionSettings(150,2.5))
            self.assertEqual(self.groups["Mesh"]["BudgetSeconds"],75)
            collision.folding_step.setValue(1.)
            collision.loadSettings()
            self.assertEqual(collision.folding_step.value(),2.5)
            reopened=mesh.CollisionPreferences()
            self.assertEqual(reopened.folding_budget.value(),150)
