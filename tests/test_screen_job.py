"""Numerical screening jobs and Qt owner-thread boundaries."""
import os
import time
import unittest
from threading import Event, get_ident
from unittest.mock import Mock

from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.commands.screen_job import start_screen_job

try:
    from PySide2 import QtCore, QtWidgets
except ImportError:
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        QtWidgets = None


def example():
    tool = ((0,0,0), (10,0,0), (0,10,0))
    tree = mesh._tree([(mesh._bounds(tool), tool)], lambda: None)
    triangle = ((1,1,-1), (1,1,1), (2,1,1))
    return (("A", triangle), ("A", triangle), ("B", triangle)), (("punch", tree), ("die", tree))


class NumericTests(unittest.TestCase):
    def test_order_deduplication_and_stroke(self):
        triangles, trees = example()
        def screen(stroke, excluded=()):
            return mesh._crossing_pairs(triangles, trees, excluded, stroke,
                                        time.perf_counter()+5, lambda: False)
        self.assertEqual(screen(0), [("punch","A"), ("die","A"), ("punch","B"), ("die","B")])
        self.assertEqual(screen(10, (("die","A"),)), [("die","B")])

    def test_deadline_reaches_synchronous_caller(self):
        def steps():
            try:
                yield lambda stop: mesh._crossing_pairs(*example(), (), 0, 0, stop)
            except mesh.MeshBudgetExpired:
                return "timeout"
        self.assertEqual(mesh.run_inline(steps()), "timeout")


@unittest.skipIf(QtWidgets is None, "requires Qt")
class QtJobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        p = self.panel = QtWidgets.QWidget()
        p.session = object()
        p._task_progress_busy = False
        p._operation_overrides = {}
        p._tool_plan_key = lambda: "plan"
        p._playback_alive = lambda: True
        p._qt_is_valid = lambda obj: True
        p._set_task_busy = lambda state: setattr(p, "_task_progress_busy", state)
        p._set_task_result = Mock()
        p.status = Mock()
        self.addCleanup(p.close)

    def drive(self, steps, action=None):
        p = self.panel
        start_screen_job(p, QtCore, QtWidgets, "Mesh", 2, steps)
        self.assertTrue(p._task_progress_busy)
        end = time.monotonic()+4
        while p._task_progress_busy and time.monotonic() < end:
            self.app.processEvents()
            if action and p._screen_job and p._screen_job.future:
                action(p._screen_job)
                action = None
            time.sleep(.001)
        self.assertFalse(p._task_progress_busy)
        self.assertIsNone(p._screen_job)

    def test_numeric_worker_and_main_thread_resume(self):
        owner = get_ident()
        seen = []
        def steps(job):
            job.progress(0, "B01")
            result = yield lambda stop: (get_ident(), mesh._crossing_pairs(
                *example(), (), 0, time.perf_counter()+2, stop))
            job.before_commit()
            seen.append((get_ident(), result))
        self.drive(steps)
        self.assertEqual(seen[0][0], owner)
        self.assertNotEqual(seen[0][1][0], owner)
        self.assertEqual(len(seen[0][1][1]), 4)

    def test_cancel_during_worker_never_applies(self):
        stopped = Event()
        started = Event()
        commits = []
        def worker(stop):
            started.set()
            end = time.monotonic()+2
            while not stop() and time.monotonic()<end:
                time.sleep(.001)
            if stop():
                stopped.set()
        def steps(job):
            yield worker
            job.before_commit()
            commits.append(True)
        def cancel(job):
            self.assertTrue(started.wait(1))
            job.dialog.reject()
        self.drive(steps, cancel)
        self.assertTrue(stopped.wait(1))
        self.assertFalse(commits)
        self.assertEqual(self.panel._set_task_result.call_args[0][1], "warning")

    def test_changed_tooling_discards_result(self):
        commits = []
        def steps(job):
            yield lambda stop: 1
            job.before_commit()
            commits.append(True)
        self.drive(steps, lambda job: self.panel._operation_overrides.update(B01=object()))
        self.assertFalse(commits)
        self.assertEqual(self.panel._set_task_result.call_args[0][1], "error")

    def test_auto_and_mesh_agree_with_inline_for_same_geometry(self):
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        from freecad.bendseq.commands import auto_tooling as auto
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        owner = get_ident()
        triangles, trees = example()
        confirmations = []
        steps = [NS(operation_id="B01", bend_id="B01", target_angle_deg=90)]

        class State:
            bends = {"B01": NS(axis_xyz=((0,0,0), (50,0,0)))}

            def set_angle(self, bend, angle):
                self.angles[bend] = angle

        class Sequence:
            operation_steps = steps
            fold_state = State()
            active_operation_id = "B01"

            def reset(self):
                self.fold_state.angles = {}

            def select_operation(self, index):
                self.active_operation_id = steps[index].operation_id

        class Cycle:
            upper_z_mm, contact_z_mm, bottom_z_mm = 10, 5, 0
            active_bend_id = "B01"
            current_angle_deg, target_angle_deg = 0, 90
            coupled_kinematics = NS(stroke_for_angle=lambda angle: angle/18)

            def __init__(self, sequence, tooling, config):
                self.sequence = sequence

            def _sync_bounds_and_orientation_for_active_bend(self):
                pass

            def current_workpiece_placement_3d(self):
                return placement

        from collections import namedtuple
        placement = namedtuple("Pose", "rotation translation")((), ())
        tools = [NS(kind=k, tool_id=name, validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
                 for k, name in [(auto.ToolKind.PUNCH, "P"), (auto.ToolKind.DIE, "D")]]
        setup = ToolingSetup2D(punch=tools[0], die=tools[1], match_active_bend_length=True)
        setup.virtual_segments = ((), ())
        preview = NS(sequence=Sequence(), tooling=setup, config=None,
                     loading_orientation_by_bend={}, assisted_retract_preview_bends=set())
        session = NS(fold_state=State())

        def confirm(*args, **kwargs):
            confirmations.append(get_ident())
            return 1., {}, False, None, None, None

        die = NS(machine_shape=object(), mesh_generation=object())
        die_tree = trees[1][1]

        def tool_trees(*args):
            yield None
            return {"die": (die, die_tree)}

        results = []
        def check(job):
            report = yield from mesh.mesh_steps(session, preview, ("B01",))
            choice = yield from auto._selection_steps(
                session, preview, steps, tools, 10, 1e-4, lambda *args: None,
                pinned={"B01": setup}, background=True)
            job.before_commit()
            results.append((report, choice))

        with patch.multiple(mesh, PressCycleController=Cycle, _native_tool_trees=tool_trees,
                            _sheet_triangles=lambda *args: triangles, _confirm_crossing=confirm):
            inline = mesh.screen_mesh_sequence(session, preview, ("B01",))
            self.drive(check)
            def fast_trial(job):
                early_result = yield from mesh.mesh_steps(session, preview, ("B01",), stop_on_collision=True)
                job.before_commit()
                results.append(early_result)

            self.drive(fast_trial)
            early = results[1]
            self.assertEqual(early["samples"], 1)
            self.assertEqual(early["completed"], [])
            self.assertEqual(early["pending"], ["B01"])
            self.assertEqual(early["reason"], "FIRST_CONFIRMED_COLLISION")
            self.assertEqual(early["findings"], inline["findings"][:1])
            with patch.object(mesh, "_confirm_crossing", return_value=(1., {}, True, None, None, None)):
                conditional = mesh.screen_mesh_sequence(session, preview, ("B01",), stop_on_collision=True)
                self.assertEqual(conditional["samples"], 15)
                self.assertEqual(len(conditional["conditional_findings"]), 2)
                self.assertFalse(conditional["findings"])
            with patch.object(mesh, "_confirm_crossing", return_value=(0., None, False, None, None, None)):
                clear = mesh.screen_mesh_sequence(session, preview, ("B01",), stop_on_collision=True)
                self.assertEqual(clear["samples"], 15)
                self.assertEqual(clear["completed"], ["B01"])
            def unresolved_first(session, state, component, *args, **kwargs):
                if component == "A":
                    raise ValueError("invalid test solid")
                return 1., {}, False, None, None, None

            with patch.object(mesh, "_confirm_crossing", side_effect=unresolved_first):
                unresolved = mesh.screen_mesh_sequence(session, preview, ("B01",), stop_on_collision=True)
                self.assertEqual(unresolved["samples"], 15)
                self.assertTrue(unresolved["unresolved"])
                self.assertTrue(unresolved["findings"])
            cache = mesh.SheetSamples()

            def candidate(**kwargs):
                result = mesh.screen_mesh_sequence(session, preview, ("B01",),
                                                   sheet_samples=cache, **kwargs)
                self.assertEqual(result["completed"], ["B01"], result)
                self.assertEqual(result["samples"], 15)
                return result["findings"]

            self.assertEqual(candidate(), inline["findings"])
            self.assertEqual(candidate(), inline["findings"])
            self.assertEqual((cache.occ_calls, cache.occ_hits["die"]), (2, 2))
            self.assertFalse(cache.clear_tools["die"])  # reported pairs were filtered
            callback = Mock()
            self.assertEqual(candidate(on_collision=callback, stop_on_collision=True), inline["findings"])
            self.assertEqual(callback.call_count, 2)
            self.assertEqual(cache.occ_calls, 4)
            die.mesh_generation = object()
            far = ((0,0,50), (10,0,50), (0,10,50))
            die_tree = mesh._tree([(mesh._bounds(far), far)], lambda: None)
            self.assertEqual(candidate(), [])
            skips = cache.skips["die"]
            self.assertEqual(candidate(), [])
            self.assertEqual(cache.skips["die"] - skips, 15)
            die.mesh_generation = object()
            die_tree = trees[1][1]
            self.assertEqual(candidate(), inline["findings"])
            self.assertEqual(cache.occ_calls, 6)
        report, choice = results[0]
        self.assertEqual(choice, ({}, ["B01"], {}))
        self.assertEqual(report["samples"], 15)
        self.assertEqual(len(report["findings"]), 2)
        self.assertEqual(set(confirmations), {owner})
        for result in (inline, report):
            result.pop("elapsed_seconds")
        self.assertEqual(inline, report)

    def test_build_tree_in_worker_then_reuse_on_owner(self):
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        owner = get_ident()
        threads = []
        shape = Mock()
        shape.tessellate.return_value = (
            [NS(x=x, y=y, z=0) for x, y in ((0, 0), (1, 0), (0, 1))], [(0, 1, 2)])
        tool = NS(machine_shape=shape, mesh_generation=object())
        build = mesh._build_tree
        results = []

        def observe(triangles, deadline, cancelled):
            threads.append(get_ident())
            return build(triangles, deadline, cancelled)

        def steps(job):
            for _ in range(2):
                result = yield from mesh._mesh_preparation(
                    "die", tool, lambda: None, True, time.perf_counter()+3)
                results.append(result[1])

        with patch.object(mesh, "_build_tree", observe):
            self.drive(steps)
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], owner)
        self.assertIs(results[0], results[1])
        shape.tessellate.assert_called_once()
        for deadline, stop in ((0, False), (float("inf"), True)):
            with self.assertRaises(mesh.MeshBudgetExpired):
                build(((),), deadline, lambda: stop)

    def test_close_while_running_without_timer_or_callback(self):
        running, stopped, released = Event(), Event(), Event()
        callback = Mock()

        def work(stop):
            running.set()
            end = time.monotonic()+2
            while not stop() and time.monotonic() < end:
                time.sleep(.001)
            if stop():
                stopped.set()

        def steps(job):
            try:
                yield work
            finally:
                released.set()

        def close(job):
            self.assertTrue(running.wait(1))
            job.on_finished = callback
            self.panel._playback_alive = lambda: False
            job.close()
            job.close()
            self.assertTrue(released.is_set())
            self.assertIsNone(self.panel._screen_job)
            job._step()

        self.drive(steps, close)
        self.assertTrue(stopped.wait(1))
        callback.assert_not_called()

    def test_repeated_runs_release_worker_threads(self):
        import threading
        workers = set()

        def steps(job):
            worker = yield lambda stop: threading.current_thread()
            workers.add(worker)
            job.before_commit()

        for _ in range(12):
            self.drive(steps)
        self.assertEqual(len(workers), 12)
        for worker in workers:
            worker.join(timeout=1)
            self.assertFalse(worker.is_alive())

    def test_destroyed_panel_cancels_pending_job(self):
        panel = QtWidgets.QWidget()
        panel.session = object()
        panel._operation_overrides = {}
        panel._tool_plan_key = lambda: "plan"
        panel._task_progress_busy = False
        panel._set_task_busy = Mock()
        panel._set_task_result = Mock()
        panel._playback_alive = lambda: True
        callback = Mock()

        def steps(job):
            yield lambda stop: None

        start_screen_job(panel, QtCore, QtWidgets, "Mesh", 1, steps, callback)
        job = panel._screen_job
        panel.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
        self.assertTrue(job.finished)
        self.assertTrue(job.cancelled.is_set())
        self.assertIsNone(panel._screen_job)
        callback.assert_not_called()
