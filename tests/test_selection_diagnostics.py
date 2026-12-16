"""Regression cases from the 10- and 12-bend desktop sessions."""
import json
import os
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch

from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.core.kinematics2d.debug_journal import DesktopDebugJournal
from freecad.bendseq.ui.localization import tr


class SelectionDiagnostics(unittest.TestCase):
    def test_orientation_source_placeholder(self):
        for language in ("ru", "en"):
            text = tr("orientation_collisions_in_this_orientation_have_not_been_checked",
                      operation="B02", pose="180°", source="manual", language=language)
            for field in ("B02", "180°", "manual"):
                self.assertIn(field, text)

    def test_separate_journals(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, SMBS_DEBUG_LOG_DIR=root):
            a, b = DesktopDebugJournal(), DesktopDebugJournal()
            self.assertNotEqual(a.path, b.path)
            for journal in (a, b):
                events = json.loads(journal.path.read_text(encoding="utf-8"))["events"]
                self.assertEqual([x["session_id"] for x in events], [journal.session_id])

    def run_selection(self, clear=False, fixed=False):
        tools = [NS(kind=k, tool_id=name, validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
                 for k, name in [(auto.ToolKind.PUNCH, "P1"), (auto.ToolKind.PUNCH, "P2"),
                                 (auto.ToolKind.DIE, "D1"), (auto.ToolKind.DIE, "D2")]]
        base = auto.ToolingSetup2D(match_active_bend_length=True)
        session = NS(fold_state=NS(bends={"B02": NS(axis_xyz=((0,0,0),(50,0,0)))}))
        pinned = {"B02": auto.candidate_setup(base, tools[0], tools[2], 50)} if fixed else {}
        calls = []
        events = []

        def screen(*args, **kw):
            pair = kw["operation_tools"]["B02"]
            calls.append((pair.punch.tool_id, pair.die.tool_id))
            hit = dict(component="panel", occ_overlap_volume_mm3=1.5)
            return dict(pending=[], unresolved=[], samples=15,
                        findings=[] if clear or len(calls)==1 else [hit],
                        conditional_findings=[hit] if not clear and len(calls)==1 else [])

        with patch.object(auto, "screen_mesh_sequence", screen), \
                patch.object(auto, "is_debug_log_enabled", return_value=True), \
                patch.object(auto, "debug_event", lambda name, **data: events.append((name, data))):
            result = auto.select_tools(session, NS(tooling=base), [NS(operation_id="B02", bend_id="B02")],
                                       tools, 30, .001, lambda *args: None, pinned=pinned, rejected={})
        self.assertEqual(dict(events)["AUTO_TOOLING_SCOPE"]["pinned"], fixed)
        self.assertEqual(dict(events)["AUTO_TOOLING_RESOURCES"]["cache"]["capacity"], 12)
        return calls, result, events

    def test_worker_and_dispatch_are_not_double_counted(self):
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
        clock = [0.]

        def worker(cancelled):
            clock[0] += 3
            return 42

        def steps():
            clock[0] += 1
            yield None
            profile.switch("sheet")
            clock[0] += 2
            result = yield worker
            profile.switch("confirmation")
            clock[0] += 4
            return result

        with patch.object(mesh, "perf_counter", side_effect=lambda: clock[0]):
            profile = mesh.ScreenProfile()
            job = profile.drive(steps())
            self.assertIsNone(next(job))
            clock[0] += 5
            work = job.send(None)
            clock[0] += 6
            with self.assertRaises(StopIteration) as done:
                job.send(work(lambda: False))
            self.assertEqual(done.exception.value, 42)
        self.assertEqual(profile.seconds, dict(panels=1, tools=0, sheet=2, confirmation=4,
                                               tree_build=0, mesh=3, dispatch=6, ui_yield=5))

    def test_profile_preserves_worker_errors(self):
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh

        def steps():
            try:
                yield lambda cancelled: 1 / 0
            except ZeroDivisionError:
                return "caught"

        self.assertEqual(mesh.run_inline(mesh.ScreenProfile().drive(steps())), "caught")

    def test_trial_and_run_totals(self):
        _, _, events = self.run_selection(clear=True)
        for name, data in events:
            if name in ("AUTO_TOOLING_TRIAL", "AUTO_TOOLING_PROFILE"):
                self.assertAlmostEqual(sum(data["stage_seconds"].values()) +
                                       data.get("outside_trials_seconds", 0), data["elapsed_seconds"])
        self.assertIn("AUTO_TOOLING_PROFILE", dict(events))

    def test_b02_full_search_and_conditional(self):
        calls, result, events = self.run_selection()
        self.assertEqual(len(set(calls)), 4)
        self.assertEqual(result, ({}, ["B02"], {}))
        first = next(data for name, data in events if name == "AUTO_TOOLING_SCREEN")
        self.assertEqual(first["conditional_findings"][0]["occ_overlap_volume_mm3"], 1.5)

    def test_b02_fixed_pair_only(self):
        calls, result, _ = self.run_selection(fixed=True)
        self.assertEqual(calls, [("P1", "D1")])
        self.assertEqual(result, ({}, ["B02"], {}))

    def test_keep_alternative_punches_skip_dominated_die(self):
        calls, (chosen, _, _), _ = self.run_selection(clear=True)
        self.assertEqual(calls, [("P1", "D1"), ("P2", "D1")])
        self.assertEqual(chosen["B02"].die.tool_id, "D1")
