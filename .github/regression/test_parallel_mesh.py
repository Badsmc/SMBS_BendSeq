"""Prove deterministic multi-process numeric screening and safe serial fallback."""
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident
from time import perf_counter, sleep
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
import os

from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d import parallel_mesh as parallel


def sample(chunks):
    with patch.object(mesh, "_sheet_geometry", return_value=iter(chunks)):
        return mesh.run_inline(mesh._sheet_sample(None, None, None, None, lambda: None))


def scan(data, trees, stroke=0., reported=(), stop=lambda: False):
    return mesh._crossing_pairs(data, trees, reported, stroke, perf_counter()+15., stop, indexed=True)


def crossing_fixture():
    tool = ((0., 0., 0.), (10., 0., 0.), (0., 10., 0.))
    tree = mesh._tree([(mesh._bounds(tool), tool)], lambda: None)
    crossing = ((1., 1., -1.), (1., 1., 1.), (2., 1., 1.))
    clear = ((1., 1., 0.), (1., 2., 0.), (2., 1., 0.))
    facets = ((0, 1, 2),)*12
    chunks = (("A", clear, facets), ("B", crossing, facets),
              ("A", crossing, facets), ("C", crossing, facets), ("B", clear, facets))
    return sample(chunks), (("clamps", tree), ("die", tree), ("punch", tree))


def dense_fixture(side=32):
    points = tuple((float(i), float(j), 0.) for i in range(side+1) for j in range(side+1))
    facets = tuple(f for i in range(side) for j in range(side)
                   for a in (i*(side+1)+j,) for f in ((a,a+1,a+side+1), (a+1,a+side+2,a+side+1)))
    data = sample(tuple((str(k), points, facets) for k in range(4)))
    vertices = tuple((float(i)*2, float(j)*2, 0.) for i in range(side//2+1) for j in range(side//2+1))
    n = side//2+1
    tris = [(vertices[a],vertices[a+1],vertices[a+n]) for i in range(n-1) for j in range(n-1) for a in (i*n+j,)]
    tree = mesh._tree([(mesh._bounds(t),t) for t in tris],lambda:None)
    return data, (("punch", tree), ("die", tree))


class ParallelTests(TestCase):
    def test_small_scan_does_not_spawn_and_failed_backend_is_serial(self):
        data, trees = crossing_fixture()
        expected = scan(data, trees)
        pool = parallel.NumericMeshPool()
        self.addCleanup(pool.close)
        with patch.object(pool, "_capacity", return_value=2), \
                patch.object(pool, "_start", return_value=False) as start:
            self.assertEqual(pool.run(lambda stop: scan(data, trees, stop=stop), lambda: False), expected)
            start.assert_not_called()
            with patch.object(parallel, "_MIN_WORK", 1):
                self.assertEqual(pool.run(lambda stop: scan(data, trees, stop=stop), lambda: False), expected)
                start.assert_called_once()
        self.assertEqual(pool.serial_fallbacks, 1)
        self.assertFalse(pool.worker_pids)

    def test_real_workers_preserve_first_index_tool_order_and_reported_exclusions(self):
        data, trees = crossing_fixture()
        pool = parallel.NumericMeshPool()
        self.addCleanup(pool.close)
        with patch.object(parallel, "_MIN_WORK", 1):
            for stroke, exclusions in ((0., ()), (0., (("punch", "B"),)), (.25, ()), (-.25, (("die", "C"),))):
                expected = scan(tuple(data), trees, stroke, exclusions)
                self.assertEqual(pool.run(lambda stop: scan(data, trees, stroke, exclusions, stop), lambda:False), expected)
        if not pool.parallel_scans:
            self.skipTest("matching standalone Python workers unavailable; serial parity verified")
        self.assertTrue(2 <= len(pool.worker_pids) <= parallel._MAX_WORKERS)
        self.assertNotIn(os.getpid(), pool.worker_pids)
        self.assertGreaterEqual(pool.parallel_scans, 2)

    def test_cancelled_parallel_scan_discards_partial_output(self):
        data, trees = dense_fixture(48)
        pool = parallel.NumericMeshPool()
        self.addCleanup(pool.close)
        stop = Event()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(pool.run, lambda cancelled: scan(data, trees, stop=cancelled), stop.is_set)
            deadline = perf_counter()+4.
            while not pool.worker_pids and not future.done() and perf_counter()<deadline:
                sleep(.005)
            if not pool.worker_pids:
                stop.set()
                try:
                    future.result(timeout=3.)
                except mesh.MeshBudgetExpired:
                    pass
                self.skipTest("standalone Python workers unavailable")
            processes = tuple(pool._processes)
            stop.set()
            with self.assertRaises(mesh.MeshBudgetExpired):
                future.result(timeout=3.)
        self.assertFalse(pool._processes)
        for process in processes:
            process.wait(timeout=3.)

    def test_reaper_joins_exchanges_before_closing_and_ignores_invalid_pipes(self):
        calls = []
        first, second = Mock(), Mock()
        executor = Mock()
        first.wait.side_effect = lambda **kw: calls.append("wait-first")
        second.wait.side_effect = lambda **kw: calls.append("wait-second")
        executor.shutdown.side_effect = lambda **kw: calls.append("join")
        def bad_close():
            calls.append("first-stdin")
            raise OSError(22, "Invalid argument")
        first.stdin.close.side_effect = bad_close
        first.stdout.close.side_effect = lambda: calls.append("first-stdout")
        second.stdin.close.side_effect = lambda: calls.append("second-stdin")
        second.stdout.close.side_effect = lambda: calls.append("second-stdout")
        parallel._reap((first, second), executor)
        self.assertEqual(calls, ["wait-first", "wait-second", "join", "first-stdin",
                                 "first-stdout", "second-stdin", "second-stdout"])
        executor.shutdown.assert_called_once_with(wait=True, cancel_futures=True)

    def test_repeated_pool_close_releases_all_pipes(self):
        # Exercise real subprocess handles, including both idle and active
        # exchanges. No hidden worker should survive reopening a screen.
        if not parallel._python_executable() or parallel.automatic_workers(2) < 2:
            self.skipTest("standalone Python workers unavailable")
        retired = []
        started = []
        for _ in range(8):
            pool = parallel.NumericMeshPool()
            self.addCleanup(pool.close)
            self.assertTrue(pool._start())
            processes = tuple(pool._processes)
            started.extend(processes)
            # Even an outstanding IPC future returning its first packet must
            # be finished before the stream is closed by the reaper.
            future = pool._executor.submit(parallel._exchange, processes[0], (), perf_counter()+5)
            retired.append(future)
            pool.close()
            pool.close()
            self.assertFalse(pool._processes)
        for process in started:
            process.wait(timeout=5)
        deadline = perf_counter()+5
        while perf_counter()<deadline and not all(
                p.stdin.closed and p.stdout.closed for p in started):
            sleep(.01)
        self.assertTrue(all(p.stdin.closed and p.stdout.closed for p in started))
        self.assertTrue(all(f.done() for f in retired))

    def test_private_packet_cannot_load_arbitrary_classes(self):
        import io
        import pickle
        pipe = io.BytesIO()
        parallel._write_packet(pipe, ("ok", [(1, ("die", "P1"))]))
        pipe.seek(0)
        self.assertEqual(parallel._read_packet(pipe), ("ok", [(1, ("die", "P1"))]))
        bad = io.BytesIO()
        parallel._write_packet(bad, NS(unexpected="data"))
        bad.seek(0)
        with self.assertRaises(pickle.UnpicklingError):
            parallel._read_packet(bad)

    def test_no_freecad_executable_launch(self):
        with patch.object(parallel.sys, "executable", "/fake/FreeCAD.exe"), \
             patch.object(parallel.Path, "is_file", return_value=False):
            self.assertIsNone(parallel._python_executable())

    def test_qt_mesh_job_uses_workers_but_keeps_occ_on_owner(self):
        try:
            import FreeCAD as App
            import Part
            try:
                from PySide2 import QtCore, QtWidgets
            except ImportError:
                from PySide6 import QtCore, QtWidgets
        except ImportError:
            self.skipTest("requires FreeCAD solids and Qt")
        from freecad.bendseq.commands.screen_job import start_screen_job
        from freecad.bendseq.core.kinematics2d.native_tool_loader import LoadedTool
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        owner = get_ident()
        pose = namedtuple("Pose", "rotation translation")(((1,0,0),(0,1,0),(0,0,1)),(0,0,0))
        solids = {"P1":Part.makeBox(100,10,2), "P2":Part.makeBox(100,10,2,App.Vector(0,10,0))}
        chunks = []
        for name, sheet in solids.items():
            vertices, facets = sheet.tessellate(.1)
            chunks.append((name, tuple(map(tuple, vertices)), tuple(map(tuple, facets))))
        die_shape = Part.makeBox(100,10,5,App.Vector(-90,4,0))
        die = LoadedTool("D", "DIE", "", die_shape, die_shape, 0, 90)
        _, tree = mesh._prepared_mesh("die", die, lambda: None, True)

        class Panels:
            def prepare_steps(self, *args):
                yield None
                return {}, solids

        class Cycle:
            upper_z_mm = contact_z_mm = bottom_z_mm = 1.
            active_bend_id = "B01"
            current_angle_deg = target_angle_deg = 0.
            coupled_kinematics = NS(stroke_for_angle=lambda _:0.)
            def __init__(self, sequence, tooling, config):
                self.sequence = sequence
            def _sync_bounds_and_orientation_for_active_bend(self):
                pass
            def current_workpiece_placement_3d(self):
                return pose

        def trees(*args):
            yield None
            return {"die":(die,tree)}

        state = NS(bends={"B01":NS(axis_xyz=((0,0,0),(100,0,0)))}, angles={},
                   transforms={key:pose for key in solids}, set_angle=lambda *_:None)
        sequence = NS(fold_state=state, reset=lambda:None, select_operation=lambda _:None, active_operation_id="B01")
        setup = ToolingSetup2D(match_active_bend_length=True, virtual_segments=((),()))
        preview = NS(sequence=sequence, tooling=setup, config=None,
                     loading_orientation_by_bend={}, assisted_retract_preview_bends=set())
        panel = QtWidgets.QWidget()
        self.addCleanup(panel.close)
        panel.session = NS()
        panel._screen_job = None
        panel._task_progress_busy = False
        panel._operation_overrides = {}
        panel._tool_plan_key = lambda: "plan"
        panel._playback_alive = lambda: True
        panel._qt_is_valid = lambda _: True
        panel._set_task_busy = lambda busy: setattr(panel, "_task_progress_busy", busy)
        panel._set_task_result = Mock()
        panel.status = Mock()
        results, occ_threads = [], []
        confirmation = mesh._confirm_crossing
        def confirm(*args, **kwargs):
            occ_threads.append(get_ident())
            return confirmation(*args, **kwargs)
        def steps(job):
            result = yield from mesh.mesh_steps(panel.session, preview, ("B01",), panel_geometry=Panels())
            job.before_commit()
            results.append((result, job.numeric_pool.parallel_scans))
        with patch.multiple(mesh, PressCycleController=Cycle, _native_tool_trees=trees,
                            _sheet_geometry=lambda *args: iter(chunks), _confirm_crossing=confirm), \
                patch.object(parallel, "_MIN_WORK", 1):
            expected = mesh.screen_mesh_sequence(panel.session, preview, ("B01",), panel_geometry=Panels())
            expected.pop("elapsed_seconds")
            self.assertEqual(expected["samples"], 15)
            self.assertEqual(len(expected["findings"]), 2)
            occ_threads.clear()
            start_screen_job(panel, QtCore, QtWidgets, "Mesh", 1, steps)
            deadline = perf_counter()+6.
            while panel._task_progress_busy and perf_counter()<deadline:
                app.processEvents()
                sleep(.001)
            self.assertFalse(panel._task_progress_busy)
        self.assertTrue(results)
        report, scans = results[0]
        report.pop("elapsed_seconds")
        self.assertEqual(report, expected)
        self.assertEqual(occ_threads, [owner, owner])
        if not scans:
            self.skipTest("standalone Python workers unavailable; native Qt/OCC parity verified")
