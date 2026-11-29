from types import SimpleNamespace
import unittest

from freecad.bendseq.core.kinematics2d.press_cycle import CyclePhase
from freecad.bendseq.core.kinematics2d.station_collision import check_station_tool_overlap

try:
    import FreeCAD as App
    import Part
except ImportError:
    App = Part = None


@unittest.skipIf(Part is None, "Requires FreeCAD Part for real common-volume tests")
class NativeStationCollisionTests(unittest.TestCase):
    @staticmethod
    def box(x, y, z, size=2):
        return Part.makeBox(size, size, size, App.Vector(x, y, z))

    def test_overhanging_panel_hits_neighbor_when_active_station_is_clear(self):
        sheet = (("P2", self.box(95, 10, 1)),)
        active = SimpleNamespace(machine_shape=self.box(-100, 10, 1), tool_id="D1")
        neighbor = SimpleNamespace(machine_shape=self.box(94, 10, 1, 4), tool_id="D2")
        meshes = (("S1", "die", active, ()), ("S2", "die", neighbor, ()))
        hit = check_station_tool_overlap(
            sheet, meshes, 8, active_station="S1", active_bend="B1", phase=CyclePhase.TRANSFER,
        )
        self.assertEqual((hit.station_id, hit.tool_id, hit.sheet_component), ("S2", "D2", "P2"))
        self.assertAlmostEqual(hit.volume_mm3, 8.0)

    def test_all_punches_follow_shared_ram_and_contact_is_not_penetration(self):
        sheet = (("P2", self.box(95, 10, 5)),)
        die = SimpleNamespace(machine_shape=self.box(95, 10, 3), tool_id="D2")
        punch = SimpleNamespace(machine_shape=self.box(95, 10, 0), ram_z_mm=0,
                                validity_proof=None, kind="PUNCH", tool_id="P2")
        from freecad.bendseq.core.kinematics2d.native_tool_loader import LoadedTool
        punch = LoadedTool(punch.tool_id, punch.kind, "", punch.machine_shape,
                           punch.machine_shape, 1, 85)
        meshes = (("S2", "die", die, ()), ("S2", "punch", punch, ()))
        args = dict(active_station="S1", active_bend="B1", phase=CyclePhase.BENDING)
        self.assertIsNone(check_station_tool_overlap(sheet, meshes, 10, **args))
        self.assertEqual(check_station_tool_overlap(sheet, meshes, 6, **args).tool_kind, "punch")


    def test_machine_obstacles_use_absolute_offsets(self):
        sheet = (("P2", self.box(90, 20, 22)),)
        args = dict(active_station="S1", active_bend="B1", phase=CyclePhase.TRANSFER)
        for kind in ("frame", "beam", "clamp", "gauge"):
            with self.subTest(kind=kind):
                local = self.box(0, 0, 0)
                obstacle = kind, "fixture", local, (90, 20, 22)
                hit = check_station_tool_overlap(sheet, (), 12, machine_obstacles=(obstacle,), **args)
                self.assertEqual((hit.station_id, hit.tool_kind, hit.tool_id), (None, kind, "fixture"))
                self.assertAlmostEqual(hit.volume_mm3, 8.0)
                self.assertAlmostEqual(local.BoundBox.ZMin, 0.0)
                obstacle = kind, "fixture", local, (90, 20, 24)
                self.assertIsNone(check_station_tool_overlap(
                    sheet, (), 12, machine_obstacles=(obstacle,), **args
                ))

    def test_scene_collision_geometry_uses_coin_mount_and_clamp_dimensions(self):
        from freecad.bendseq.ui.coin3d_machine import CoinMachineScene, _local_shape

        local = _local_shape(self.box(3, 7, 9), App.Vector(3, 7, 8), -1)
        self.assertAlmostEqual(local.BoundBox.XMin, -2)
        self.assertAlmostEqual(local.BoundBox.YMin, -2)
        self.assertAlmostEqual(local.BoundBox.ZMin, 1)
        scene = SimpleNamespace(
            fixed_solids=(("bed", local),), beam_solid=("ram", local),
            bed_z=-60.0, beam_z=100.0, clamp_spans=((-50.0, -30.0),),
            clamp_height=25.0, clamp_depth=40.0, clamp_solid_key=None,
            clamp_config_error="", gauge_contact=(-45.0, 5.0),
            stations=(25.0,), gauge_solid=local,
        )
        frame, beam, clamp, gauge = CoinMachineScene.collision_obstacles(scene)
        self.assertEqual(frame[3], (0.0, 0.0, -60.0))
        self.assertEqual(beam[3], (0.0, 0.0, 100.0))
        self.assertEqual(gauge[3], (25.0, 45.0, 5.0))
        self.assertEqual(clamp[3], beam[3])
        box = clamp[2].BoundBox
        self.assertEqual((box.XMin, box.XMax, box.YMin, box.YMax, box.ZMin, box.ZMax),
                         (-50.0, -30.0, -20.0, 20.0, -25.0, 0.0))
        scene.beam_z += 7
        moved = tuple(CoinMachineScene.collision_obstacles(scene))[2]
        self.assertIs(moved[2], clamp[2])
        self.assertEqual(moved[3], (0.0, 0.0, 107.0))

    def test_native_shortlist_runs_both_stages_without_mutating_the_part(self):
        import test_station_cycle
        from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
        from freecad.bendseq.core.kinematics2d.station_fast_search import search_station_candidates

        fixture = test_station_cycle.StationCycleTests()
        fixture.setUp()
        vertices = dict(fixture.outlines, flange=((0, 3), (20, 3), (20, 22), (0, 22)))
        panels = tuple(SimpleNamespace(panel_id=pid) for pid in vertices)
        faces = tuple(
            Part.Face(Part.makePolygon([App.Vector(x, y, 0) for x, y in (*loop, loop[0])]))
            for loop in vertices.values()
        )
        session = SimpleNamespace(controller=fixture.source, panel_vertices_xy=vertices,
                                  panel_build=SimpleNamespace(panels=panels, panel_faces=faces))
        witness = self.box(110, -200, -100, 10)
        meshes = (("S2", "die", SimpleNamespace(tool_id="fixture", machine_shape=witness), ()),)
        report = search_station_candidates(
            fixture.setup, session, fixture.profiles, meshes, CycleConfig(),
            fixed_orientations={"A.1": False, "A.2": True}, limit_seconds=2,
        )
        self.assertEqual(report.candidates[0].station_assignments, fixture.setup.assignments)
        self.assertGreater(report.checks[0]["samples"], 10)
        self.assertEqual(fixture.source.fold_state.angles, {"A": 0.0})
