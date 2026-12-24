"""Collision evidence follows the applied setup, not an earlier program."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
import os

from freecad.bendseq.commands.mesh_review import mesh_review_mixin
from freecad.bendseq.commands.collision_identity import source_stamp, verify_source, catalogue_revision
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D, ToolKind, ToolLibrary25D, ToolProfile
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.ui.pdf_export_options import current_collision_hits, sampled_operations_clear


class Workspace(mesh_review_mixin(None, None, None, Mock(), Mock(), Mock())):
    pass


class EvidenceTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        p = self.panel = Workspace()
        p.tool_library = ToolLibrary25D(self.root)
        self.cad = self.root / "punch" / "P.FCStd"
        self.cad.write_bytes(b"CAD1")
        self.sidecar = self.cad.with_suffix(".tooling.json")
        self.sidecar.write_text('{"n":1}')
        self.profile_file = p.tool_library.profile_path("P", ToolKind.PUNCH)
        self.profile_file.write_text('{"n":1}')
        self.profile = NS(tool_id="P", source_file=str(self.cad), kind=ToolKind.PUNCH,
                          punch_reversed=False, radius=1.)
        self.profile.to_dict = lambda: dict(radius=self.profile.radius, source_file=str(self.cad), metrics={"draw":0})
        p.session = NS(controller=NS(operation_steps=("B1", "B2")), bend_order=("B1", "B2"),
                       panel_build=object(), unfold_data=NS(source_object="Source"), graph=object())
        p._simulation_source = ("Doc", "Unfold")
        self.source = NS(Shape=NS(hashCode=lambda: self.source_revision))
        self.source_revision = 1
        p._activated_unfold = NS(Name="Unfold", Shape=NS(hashCode=lambda: 7),
                                  Document=NS(Name="Doc", getObject=lambda _: self.source))
        p._loaded_collision_source_stamp = source_stamp(p)
        p.tooling_setup = ToolingSetup2D(punch=self.profile)
        p._manual_sequence_prefix = ["B1", "B2"]
        p._operation_overrides = {"B1": ToolingSetup2D(punch=self.profile, length_override_mm=50.)}
        p._fast_advisory_orientation_keys = set()
        p._current_native_tooling_identity = lambda: {"clearance":p.cycle_config.initial_clearance_mm}
        p._orientations = {"B1": False}
        p._effective_operation_orientation_map = lambda: p._orientations
        p.clamps = ClampConfig.from_defaults()
        p._virtual_clamps = lambda: p.clamps
        p.backgauge_model = BackgaugeModel2D(10., 4., {"B1": BackgaugePosition2D(8., 2.)})
        p.cycle_config = CycleConfig()
        p.execution_mode = CycleExecutionMode.FULL_CYCLE
        p.press_cycle = NS(assisted_retract_preview_bends=set())
        p._program_meta = {}
        p._collision_preview_tools = {}
        p.mesh_show_collision_btn = Mock()
        p._update_operations_visual_state = Mock()
        p._set_task_result = Mock()
        p._closing = p.playing = p._task_progress_busy = p._manual_selection_enabled = False
        self.defaults = self.enterContext(patch("freecad.bendseq.ui.mesh_preferences.mesh_defaults", return_value=(60, .0001)))
        self.enterContext(patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits", return_value=(7.5, 0.)))
        self.enterContext(patch("freecad.bendseq.commands.mesh_review.interface_language", return_value="en"))
        self.capture()

    def capture(self):
        p = self.panel
        p._publish_mesh_evidence()
        p._operation_checks = {"B1": ("clear", "checked")}
        p._mesh_collision_hits = ({"operation":"B2", "tool":"punch"},)
        p._mesh_task_result_identity = p._mesh_collision_identity
        self.assertTrue(p._current_mesh_evidence())

    def test_setup_gauge_clamps_cycle_and_orientation_invalidate_without_plan_loss(self):
        p = self.panel
        old_plan = {"B2": ToolingSetup2D(punch=self.profile, length_override_mm=20.)}
        p._auto_plan = (p._tool_plan_key(), old_plan, dict(old_plan))
        self.capture()
        for change in (
                lambda: setattr(p._operation_overrides["B1"], "length_override_mm", 55.),
                lambda: setattr(old_plan["B2"], "station_xm_mm", 20.),
                lambda: p.backgauge_model.positions.update({"B1": BackgaugePosition2D(13., 2.)}),
                lambda: setattr(p, "clamps", replace(p.clamps, height_mm=30.)),
                lambda: setattr(p, "cycle_config", replace(p.cycle_config, preview_stroke_mm=5.)),
                lambda: setattr(p, "execution_mode", CycleExecutionMode.BEND_ONLY),
                lambda: p.press_cycle.assisted_retract_preview_bends.add("B2"),
                lambda: self.defaults.configure_mock(return_value=(60, .00001))):
            change()
            self.assertFalse(p._current_mesh_evidence())
            self.assertEqual(current_collision_hits(p), ())
            self.assertIs(p._operation_tools()["B2"], old_plan["B2"])
            self.capture()
        p._orientations["B1"] = True
        self.assertFalse(p._current_mesh_evidence())
        p._last_mesh_evidence_poll = 0.
        p._refresh_mesh_evidence_if_stale()
        self.assertFalse(p._operation_checks or p._mesh_collision_hits)
        self.assertIsNone(p._mesh_collision_identity)
        p._update_operations_visual_state.assert_called_once()
        self.assertIn("B1", p._operation_overrides)

    def test_changed_files_and_source_are_not_current(self):
        p = self.panel
        for path, data in ((self.cad, b"CAD2"), (self.sidecar, b'{"n":2}'), (self.profile_file, b'{"n":2}')):
            revision = catalogue_revision(p.tool_library, (self.profile,))
            stamp = path.stat().st_mtime_ns
            path.write_bytes(data)
            os.utime(path, ns=(stamp, stamp))
            self.assertNotEqual(catalogue_revision(p.tool_library, (self.profile,)), revision)
            self.assertFalse(p._current_mesh_evidence(content=True))
            self.assertEqual(current_collision_hits(p), ())
            self.capture()
        self.profile.radius = 2.
        self.assertFalse(p._current_mesh_evidence())
        self.capture()
        self.source_revision = 2
        self.assertFalse(p._current_mesh_evidence())
        with self.assertRaises(ValueError):
            verify_source(p)
        with self.assertRaises(ValueError):
            p._screen_input_identity()

    def test_animation_fields_do_not_invalidate(self):
        p = self.panel
        p.tooling_setup.ram_z_mm = 40.
        p.tooling_setup.active_bend_length_mm = 23.
        p.session.active_bend_index = 1
        self.assertTrue(p._current_mesh_evidence())

    def test_explicit_cad_content_revision_invalidates_native_cache_key(self):
        from freecad.bendseq.core.kinematics2d import native_tool_loader as loader
        p = self.panel
        with patch.object(loader, "HAS_FREECAD", True), patch.object(loader, "_cached_tool") as lookup:
            lookup.return_value = loader.LoadedTool("P", "PUNCH", str(self.cad), object(), object(), 0, 90)
            loader.load_native_punch(self.cad, library_root=self.root)
            first = lookup.call_args.args[0]
            stamp = self.cad.stat().st_mtime_ns
            self.cad.write_bytes(b"CAD9")
            os.utime(self.cad, ns=(stamp, stamp))
            self.assertFalse(p._current_mesh_evidence(content=True))
            # Even if the OS metadata is identical, the registered content
            # digest used by the native loader's key must have changed.
            loader.remember_cad_revision(self.cad, b"other revision")
            loader.load_native_punch(self.cad, library_root=self.root)
            second = lookup.call_args.args[0]
            self.assertNotEqual(first, second)
            loader.remember_cad_revision(self.cad, b"next revision")
            loader.load_native_punch(self.cad, library_root=self.root)
            self.assertNotEqual(second, lookup.call_args.args[0])

    def test_library_reload_after_same_size_edit(self):
        p = self.panel
        from dataclasses import dataclass
        @dataclass
        class Profile:
            kind: ToolKind
            tool_id: str
            source_file: str
            n: int
        def parse(data):
            return Profile(ToolKind.PUNCH, "P", str(self.cad), data["n"])
        with patch.object(ToolProfile, "from_dict", side_effect=parse):
            first = p.tool_library.load_tool("P", ToolKind.PUNCH)
            self.assertIs(p.tool_library.load_tool("P", ToolKind.PUNCH), first)
            stamp = self.profile_file.stat().st_mtime_ns
            self.profile_file.write_text('{"n":2}')
            os.utime(self.profile_file, ns=(stamp, stamp))
            second = p.tool_library.load_tool("P", ToolKind.PUNCH)
            self.assertIsNot(first, second)
            self.assertEqual(second.n, 2)

try:
    from PySide2 import QtCore, QtWidgets
except ImportError:
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        QtWidgets = None


class ScreenJobTests(TestCase):
    def setUp(self):
        if QtWidgets is None:
            self.skipTest("requires Qt")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        p = self.panel = QtWidgets.QWidget()
        self.addCleanup(p.close)
        p.session = object()
        p._screen_job = None
        p._task_progress_busy = False
        p._operation_overrides = {"B1": object()}
        p._auto_plan = ("plan", {"B2": object()})
        p.revision = 1
        p._screen_input_identity = lambda: p.revision
        p._playback_alive = lambda: True
        p._qt_is_valid = lambda _: True
        p._set_task_busy = lambda busy: setattr(p, "_task_progress_busy", busy)
        p._set_task_result = Mock()
        p._invalidate_mesh_evidence = Mock()
        p.status = Mock()

    def run_job(self, change):
        from freecad.bendseq.commands.screen_job import start_screen_job
        p = self.panel
        originals = (p._operation_overrides, p._auto_plan)
        started, released = Event(), Event()
        committed = []
        def worker(stop):
            started.set()
            deadline = monotonic()+2.
            while not stop() and not released.is_set() and monotonic()<deadline:
                sleep(.001)
            return None
        def steps(job):
            yield worker
            yield None
            job.before_commit()
            committed.append(True)
        start_screen_job(p, QtCore, QtWidgets, "Mesh", 1, steps)
        deadline = monotonic()+3.
        changed = False
        while p._task_progress_busy and monotonic()<deadline:
            self.app.processEvents()
            if started.is_set() and not changed:
                change(p)
                changed = True
                released.set()
            sleep(.001)
        self.assertTrue(changed)
        self.assertFalse(p._task_progress_busy)
        self.assertIsNone(p._screen_job)
        self.assertFalse(committed)
        self.assertIs(p._operation_overrides, originals[0])
        self.assertIs(p._auto_plan, originals[1])

    def test_cancel_keeps_plan_and_no_commit(self):
        self.run_job(lambda p: p._screen_job.dialog.reject())

    def test_changed_input_rejects_result_and_keeps_plan(self):
        self.run_job(lambda p: setattr(p, "revision", 2))
        self.panel._invalidate_mesh_evidence.assert_called_once()

class NativeSourceRevision(TestCase):
    def test_actual_FreeCAD_shape_stamp_is_stable_then_changes(self):
        try:
            import FreeCAD as App
            import Part
        except ImportError:
            self.skipTest("native FreeCAD required")
        from freecad.bendseq.commands.collision_identity import source_stamp
        doc = App.newDocument()
        try:
            obj=doc.addObject("Part::Feature","Unfold")
            obj.Shape=Part.makeBox(20,25,1)
            panel=NS(_activated_unfold=obj,session=NS(unfold_data=NS(source_object=None)))
            original=source_stamp(panel)
            self.assertEqual([source_stamp(panel) for _ in range(5)],[original]*5)
            obj.Shape=Part.makeBox(21,25,1)
            self.assertNotEqual(source_stamp(panel),original)
        finally:
            App.closeDocument(doc.Name)

class PdfSampledClear(TestCase):
    def test_only_complete_fresh_clear_evidence_allows_clear_pdf_notice(self):
        p=NS(session=object(),_mesh_collision_identity="state",
             _current_mesh_evidence=Mock(return_value=True),_mesh_collision_hits=(),
             _operation_checks={"B01":("clear","verified"),"B02":("clear","verified")})
        self.assertTrue(sampled_operations_clear(p,("B01","B02")))
        p._current_mesh_evidence.assert_called_with(content=True)
        p._operation_checks["B02"]=("warning","unchecked")
        self.assertFalse(sampled_operations_clear(p,("B01","B02")))
        self.assertTrue(sampled_operations_clear(p,("B01",)))
        p._mesh_collision_hits=({"operation":"B01"},)
        self.assertFalse(sampled_operations_clear(p,("B01",)))
        p._mesh_collision_hits=()
        p._current_mesh_evidence.return_value=False
        self.assertFalse(sampled_operations_clear(p,("B01",)))
        self.assertFalse(sampled_operations_clear(p,()))
